"""
agent/event_correlator.py  (OPTIMIZED PARALLEL REWRITE)
======================================================
Optimized version using parallel processing instead of fixed waits,
adaptive event timeouts based on file size, parallel fingerprint searches,
late reclassification from COPY to MOVE, and an asynchronous DB write queue.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import queue
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from dashboard.server import sse_broadcast_from_thread

logger = logging.getLogger(__name__)

_PAIR_TIMEOUT        = 35.0   # seconds before giving up on cross-boundary pair
_INTRA_USB_TIMEOUT   = 5.0    # seconds window for intra-USB DELETE+CREATE -> MOVE
_FINGERPRINT_DEPTH   = 2      # max folder depth to search for source file


def _fmt_size(size_bytes: Optional[int]) -> str:
    if size_bytes is None:
        return "?"
    if size_bytes >= 1024 ** 3:
        return f"{size_bytes / 1024**3:.1f} GB"
    if size_bytes >= 1024 ** 2:
        return f"{size_bytes / 1024**2:.1f} MB"
    return f"{size_bytes / 1024:.1f} KB"


def _safe_print_event(line: str) -> None:
    try:
        print(line, flush=True)
    except Exception:
        try:
            safe_line = line.encode("ascii", "replace").decode("ascii")
            print(safe_line, flush=True)
        except Exception:
            pass


def _get_clipboard_files() -> List[str]:
    """
    Query the Windows Clipboard for recently copied file paths (CF_HDROP).
    Returns list of normalized file paths.
    """
    files = []
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                data = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
                if data:
                    files = [os.path.normpath(str(f)) for f in data]
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        pass
    return files


def _search_for_file_on_usb(
    filename: str,
    size_bytes: Optional[int],
    file_hash: Optional[str],
    root_folder: str,
    max_depth: int = 3,
) -> Optional[str]:
    """
    Search the USB drive root up to max_depth for a matching file.
    """
    SIZE_TOLERANCE = 10 * 1024  # 10 KB
    filename_lower = filename.lower()
    root_folder = os.path.normpath(os.path.abspath(root_folder))
    if not os.path.isdir(root_folder):
        return None

    for dirpath, dirnames, filenames in os.walk(root_folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        
        try:
            rel = os.path.relpath(dirpath, root_folder)
            current_depth = len(Path(rel).parts) if rel != "." else 0
        except Exception:
            current_depth = 0
            
        if current_depth >= max_depth:
            dirnames.clear()
            
        for fname in filenames:
            if fname.lower() == filename_lower:
                full_path = os.path.join(dirpath, fname)
                
                # Size check
                if size_bytes is not None:
                    try:
                        candidate_size = os.path.getsize(full_path)
                    except OSError:
                        continue
                    if abs(candidate_size - size_bytes) >= SIZE_TOLERANCE:
                        continue
                        
                # Hash check
                if file_hash is not None:
                    try:
                        import hashlib
                        h = hashlib.sha256()
                        with open(full_path, "rb") as fh:
                            while chunk := fh.read(65536):
                                h.update(chunk)
                        if h.hexdigest() != file_hash:
                            continue
                    except Exception:
                        pass
                        
                return full_path
    return None


# --- 1A: Adaptive timeout helper ---

def get_timeouts(file_size_bytes):
    """
    Return (move_window, copy_delay) based on file size.
    Larger files need more time for events to stabilise.
    """
    if file_size_bytes is None:
        return (4.0, 6.0)      # Unknown size - use safe defaults
    mb = file_size_bytes / (1024 * 1024)
    if mb < 1:
        return (2.0, 3.0)      # < 1MB - very fast
    elif mb < 100:
        return (3.0, 4.0)      # 1-100MB - normal
    else:
        return (5.0, 7.0)      # > 100MB - large file, slow USB


# --- 1B: PendingEvent dataclass ---

@dataclass
class PendingEvent:
    event_dict: dict
    received_at: float
    move_window: float       # seconds to wait for MOVE partner
    copy_delay: float        # seconds before COPY/CREATE classification
    
    # State
    state: str = "WAITING"  # WAITING -> PAIRED or CLASSIFIED
    partner: Optional[dict] = None
    
    # Background fingerprint search
    fingerprint_started: bool = False
    fingerprint_thread: Optional[threading.Thread] = None
    fingerprint_result: Optional[str] = None  # path found on system, or None
    fingerprint_done: bool = False


# --- 1C: New EventCorrelator class ---

class EventCorrelator:

    def __init__(self, db_write_callback, alert_engine=None, system_folders=None, sse_callback=None):
        self._write_queue = queue.Queue()  # async DB write queue
        self._callback = db_write_callback
        self._alert_engine = alert_engine
        self._system_folders = system_folders or []
        self._sse_callback = sse_callback
        self._pending = []       # list of PendingEvent
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        
        # Recent system files history to assist fingerprinting without directory walking
        self._recent_system_files = []
        self._system_files_lock = threading.Lock()
        
        # Reclassification buffer: recently classified COPY events
        # that might need upgrading to MOVE if DELETED arrives late
        self._recent_copies = []   # list of (classified_event, time)
        self._copies_lock = threading.Lock()
        self._threads = []

    def start(self):
        if any(t.is_alive() for t in self._threads):
            return
        self._stop_event.clear()
        self._threads = []
        
        # Start three threads:
        # 1. Correlation loop (runs every 100ms - faster than before)
        t_corr = threading.Thread(
            target=self._correlation_loop,
            daemon=True,
            name="CorrelationLoopThread"
        )
        self._threads.append(t_corr)
        
        # 2. DB writer thread (reads from _write_queue)
        t_db = threading.Thread(
            target=self._db_writer_thread,
            daemon=True,
            name="DBWriterThread"
        )
        self._threads.append(t_db)
        
        # 3. Reclassification monitor thread
        t_reclass = threading.Thread(
            target=self._reclassification_monitor,
            daemon=True,
            name="ReclassificationMonitorThread"
        )
        self._threads.append(t_reclass)
        
        for t in self._threads:
            t.start()
            
        logger.info("EventCorrelator started with parallel loops.")

    def stop(self):
        self._stop_event.set()
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads = []
        
        # Force flush remaining events in self._pending
        self._process_pending(force=True)
        
        # Flush the DB write queue synchronously to avoid data loss
        while not self._write_queue.empty():
            try:
                event = self._write_queue.get_nowait()
                self._callback(event)
                
                # Broadcast to SSE
                if self._sse_callback:
                    try:
                        self._sse_callback(event)
                    except Exception as e:
                        print(f"[SSE] callback error: {e}")
                else:
                    try:
                        sse_broadcast_from_thread(event)
                    except Exception as e:
                        print(f"[SSE] broadcast_from_thread error: {e}")
                        
                if self._alert_engine:
                    self._alert_engine.check(event)
            except Exception:
                break
                
        logger.info("EventCorrelator stopped cleanly.")

    def receive_event(self, event_dict):
        """
        Called by FileWatcher for every raw event.
        
        Immediately attempts to pair with existing pending events.
        If paired -> classify right away (no waiting).
        If not paired -> add to pending buffer for later processing.
        """
        event_dict["received_at"] = time.time()
        
        # Track recently seen system files to assist fingerprint search
        if event_dict.get("watch_location") == "SYSTEM" and event_dict.get("src_path"):
            with self._system_files_lock:
                self._recent_system_files.append((event_dict["src_path"], time.time()))
                if len(self._recent_system_files) > 1000:
                    self._recent_system_files.pop(0)

        move_window, copy_delay = get_timeouts(
            event_dict.get("file_size_bytes")
        )
        pending = PendingEvent(
            event_dict=event_dict,
            received_at=time.time(),
            move_window=move_window,
            copy_delay=copy_delay
        )
        
        with self._lock:
            # IMMEDIATE PAIRING ATTEMPT
            # Scan buffer right now for a matching partner
            partner = self._find_partner(pending)
            if partner is not None:
                # Partner found immediately - classify without any delay
                self._classify_pair(pending, partner)
                # Remove partner from pending
                self._pending.remove(partner)
                return  # Don't add to pending
            
            # No immediate partner - add to pending
            self._pending.append(pending)

    def _find_partner(self, new_event: PendingEvent):
        """
        Scan self._pending for an event that pairs with new_event.
        Returns the matching PendingEvent or None.
        This runs with the lock held - must be fast.
        
        Pairing rules (same as before):
        - Different watch_location (one USB, one SYSTEM)
        - One is CREATED (destination)
        - Other is DELETED/CREATED/MODIFIED (source)
        - Same filename
        - Sizes compatible
        """
        ev = new_event.event_dict
        for existing in self._pending:
            if existing.state != "WAITING":
                continue
            ex = existing.event_dict
            
            if ev["watch_location"] == ex["watch_location"]:
                continue
            
            # Determine which is dest (CREATED) and which is src
            if ev["event_type"] == "CREATED":
                ev_dest, ev_src = ev, ex
            elif ex["event_type"] == "CREATED":
                ev_dest, ev_src = ex, ev
            else:
                continue
            
            if ev_src["event_type"] not in ("DELETED", "CREATED", "MODIFIED"):
                continue
            if ev_dest["file_name"].lower() != ev_src["file_name"].lower():
                continue
            
            # Size compatibility check
            sd = ev_dest.get("file_size_bytes")
            ss = ev_src.get("file_size_bytes")
            if sd and ss and abs(sd - ss) >= 1024 * 10:
                continue
            
            return existing
        
        return None

    def _start_fingerprint_search(self, pending: PendingEvent):
        """
        Launch a background thread to search system folders for a file
        matching this USB CREATED event's filename and size.
        Runs in parallel with MOVE detection - does NOT block the correlator.
        """
        pending.fingerprint_started = True

        def search():
            try:
                filename = pending.event_dict.get("file_name", "")
                size = pending.event_dict.get("file_size_bytes")
                result = self._search_for_file_advanced(
                    filename=filename,
                    size_bytes=size,
                    file_hash=pending.event_dict.get("file_hash"),
                )
                pending.fingerprint_result = result
                pending.fingerprint_done = True
            except Exception as e:
                import traceback
                print(f"[FingerprintSearch] Thread crashed: {e}", flush=True)
                traceback.print_exc()
        
        t = threading.Thread(target=search, daemon=True, name="FingerprintSearch")
        pending.fingerprint_thread = t
        t.start()

    def _search_for_file_advanced(
        self,
        filename: str,
        size_bytes: Optional[int],
        file_hash: Optional[str],
    ) -> Optional[str]:
        """
        Advanced, high-performance file search strategy.
        1. Check Clipboard (Ctrl+C files)
        2. Check recently seen system files (in-memory history)
        3. Walk user profile folders (depth 4, pruned)
        4. Walk other logical drives (depth 3, pruned)
        """
        SIZE_TOLERANCE = 10 * 1024  # 10 KB
        filename_lower = filename.lower()

        # Helper to verify if a candidate file matches the criteria
        def is_match(full_path: str) -> bool:
            if not os.path.isfile(full_path):
                return False
            # Name match
            if os.path.basename(full_path).lower() != filename_lower:
                return False
            # Size check
            if size_bytes is not None:
                try:
                    candidate_size = os.path.getsize(full_path)
                except OSError:
                    return False
                if abs(candidate_size - size_bytes) >= SIZE_TOLERANCE:
                    return False
            # Hash check (if available)
            if file_hash is not None:
                try:
                    import hashlib
                    h = hashlib.sha256()
                    with open(full_path, "rb") as fh:
                        while chunk := fh.read(65536):
                            h.update(chunk)
                    if h.hexdigest() != file_hash:
                        return False
                except Exception:
                    # Size match alone is sufficient if hash check fails due to read errors
                    pass
            return True

        # --- STEP 1: Clipboard Check ---
        clipboard_files = _get_clipboard_files()
        for fpath in clipboard_files:
            if is_match(fpath):
                logger.info(f"[Clipboard Match] {filename} -> {fpath}")
                return fpath

        # --- STEP 2: Recently Seen System Files ---
        with self._system_files_lock:
            # Copy to list to avoid iteration mutation
            recent_files = list(self._recent_system_files)
        
        # Sort by recency (most recent first)
        recent_files.sort(key=lambda x: x[1], reverse=True)
        for fpath, _ts in recent_files:
            if is_match(fpath):
                logger.info(f"[Recent History Match] {filename} -> {fpath}")
                return fpath

        # --- STEP 3: Walk Specific User Profile Folders ---
        user_folders = []
        home = Path.home()
        username = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        
        for sub in ["Desktop", "Documents", "Downloads", "OneDrive", "Pictures", "Music", "Videos"]:
            candidates = [
                Path("C:/Users") / username / sub,
                home / sub,
            ]
            for candidate in candidates:
                if candidate.is_dir():
                    user_folders.append(str(candidate))
                    break
        
        if home.is_dir() and str(home) not in user_folders:
            user_folders.append(str(home))

        for root_folder in user_folders:
            root_folder = os.path.normpath(os.path.abspath(root_folder))
            if not os.path.isdir(root_folder):
                continue
            
            for dirpath, dirnames, filenames in os.walk(root_folder):
                # Prune heavy/hidden directories
                dirnames[:] = [
                    d for d in dirnames 
                    if not d.startswith(".") 
                    and d.lower() not in ("appdata", "local settings", "application data", "cookies", "recent", "sendto", "start menu", "templates")
                ]
                
                try:
                    rel = os.path.relpath(dirpath, root_folder)
                    current_depth = len(Path(rel).parts) if rel != "." else 0
                except Exception:
                    current_depth = 0
                
                if current_depth >= 4:
                    dirnames.clear()
                
                for fname in filenames:
                    if fname.lower() == filename_lower:
                        full_path = os.path.join(dirpath, fname)
                        if is_match(full_path):
                            logger.info(f"[User Folder Match] {filename} -> {full_path}")
                            return full_path

        # --- STEP 4: Walk Other Logical Drives ---
        other_drives = []
        try:
            import win32api
            drives = [d for d in win32api.GetLogicalDriveStrings().split('\x00') if d]
            for drive in drives:
                drive_norm = os.path.normpath(drive)
                # Skip C:\ (handled in user folders, walking C:\ root is too slow)
                if not drive_norm.upper().startswith("C:") and drive_norm not in other_drives:
                    other_drives.append(drive_norm)
        except Exception:
            pass

        for drive in other_drives:
            if not os.path.isdir(drive):
                continue
            
            for dirpath, dirnames, filenames in os.walk(drive):
                # Prune heavy/system folders
                dirnames[:] = [
                    d for d in dirnames 
                    if not d.startswith(".") 
                    and d.upper() not in (
                        "SYSTEM VOLUME INFORMATION", "$RECYCLE.BIN", "RECOVERY",
                        "PROGRAM FILES", "PROGRAM FILES (X86)", "WINDOWS", "MSOCACHE"
                    )
                ]
                
                try:
                    rel = os.path.relpath(dirpath, drive)
                    current_depth = len(Path(rel).parts) if rel != "." else 0
                except Exception:
                    current_depth = 0
                
                if current_depth >= 3:
                    dirnames.clear()
                
                for fname in filenames:
                    if fname.lower() == filename_lower:
                        full_path = os.path.join(dirpath, fname)
                        if is_match(full_path):
                            logger.info(f"[Drive Match] {filename} -> {full_path}")
                            return full_path

        return None

    def _correlation_loop(self):
        """
        Runs every 100ms (10x faster than before).
        Checks pending events for:
        - Events whose move_window has expired (attempt COPY/CREATE classification)
        - Intra-USB move pairs
        - Late SYSTEM events that can still be paired
        """
        while not self._stop_event.is_set():
            self._process_pending()
            time.sleep(0.1)  # 100ms tick - was 500ms

    def _merge_usb_create_modify(self) -> None:
        """
        Merge USB CREATED + MODIFIED (same path, 30s window).
        Also merges duplicate CREATED events or MODIFIED events for the same path.
        """
        to_remove = []
        
        # 1. Merge MODIFIED into CREATED
        for i, ev_a in enumerate(self._pending):
            if ev_a in to_remove or ev_a.state != "WAITING":
                continue
            dict_a = ev_a.event_dict
            if dict_a["event_type"] != "CREATED" or dict_a["watch_location"] != "USB":
                continue
            for j, ev_b in enumerate(self._pending):
                if j <= i or ev_b in to_remove or ev_b.state != "WAITING":
                    continue
                dict_b = ev_b.event_dict
                if (
                    dict_b["event_type"] == "MODIFIED"
                    and dict_b["watch_location"] == "USB"
                    and dict_b["src_path"] == dict_a["src_path"]
                    and (ev_b.received_at - ev_a.received_at) <= 30.0
                ):
                    if dict_b.get("file_size_bytes") is not None:
                        dict_a["file_size_bytes"] = dict_b["file_size_bytes"]
                    if dict_b.get("file_hash") is not None:
                        dict_a["file_hash"] = dict_b["file_hash"]
                    # Update received_at and copy delays
                    ev_a.received_at = max(ev_a.received_at, ev_b.received_at)
                    new_mw, new_cd = get_timeouts(dict_a.get("file_size_bytes"))
                    ev_a.move_window = new_mw
                    ev_a.copy_delay = new_cd
                    to_remove.append(ev_b)
                    
        # 2. Merge duplicate CREATEDs
        for i, ev_a in enumerate(self._pending):
            if ev_a in to_remove or ev_a.state != "WAITING":
                continue
            dict_a = ev_a.event_dict
            if dict_a["event_type"] != "CREATED":
                continue
            for j, ev_b in enumerate(self._pending):
                if j <= i or ev_b in to_remove or ev_b.state != "WAITING":
                    continue
                dict_b = ev_b.event_dict
                if (
                    dict_b["event_type"] == "CREATED"
                    and dict_b["src_path"] == dict_a["src_path"]
                ):
                    if dict_b.get("file_size_bytes") is not None:
                        dict_a["file_size_bytes"] = dict_b["file_size_bytes"]
                    if dict_b.get("file_hash") is not None:
                        dict_a["file_hash"] = dict_b["file_hash"]
                    ev_a.received_at = max(ev_a.received_at, ev_b.received_at)
                    new_mw, new_cd = get_timeouts(dict_a.get("file_size_bytes"))
                    ev_a.move_window = new_mw
                    ev_a.copy_delay = new_cd
                    to_remove.append(ev_b)
                    
        # 3. Merge duplicate MODIFIEDs
        for i, ev_a in enumerate(self._pending):
            if ev_a in to_remove or ev_a.state != "WAITING":
                continue
            dict_a = ev_a.event_dict
            if dict_a["event_type"] != "MODIFIED" or dict_a["watch_location"] != "USB":
                continue
            for j, ev_b in enumerate(self._pending):
                if j <= i or ev_b in to_remove or ev_b.state != "WAITING":
                    continue
                dict_b = ev_b.event_dict
                if (
                    dict_b["event_type"] == "MODIFIED"
                    and dict_b["src_path"] == dict_a["src_path"]
                ):
                    if dict_b.get("file_size_bytes") is not None:
                        dict_a["file_size_bytes"] = dict_b["file_size_bytes"]
                    if dict_b.get("file_hash") is not None:
                        dict_a["file_hash"] = dict_b["file_hash"]
                    ev_a.received_at = max(ev_a.received_at, ev_b.received_at)
                    new_mw, new_cd = get_timeouts(dict_a.get("file_size_bytes"))
                    ev_a.move_window = new_mw
                    ev_a.copy_delay = new_cd
                    to_remove.append(ev_b)
                    
        for r in to_remove:
            if r in self._pending:
                self._pending.remove(r)

    def _find_intra_usb_partner(self, event: PendingEvent) -> Optional[PendingEvent]:
        """
        Look for a USB partner (CREATED for a DELETED, or DELETED for a CREATED)
        with same filename within _INTRA_USB_TIMEOUT.
        """
        ev_dict = event.event_dict
        target_type = "CREATED" if ev_dict["event_type"] == "DELETED" else "DELETED"
        for existing in self._pending:
            if existing.state != "WAITING":
                continue
            ex = existing.event_dict
            if (
                ex["watch_location"] == "USB"
                and ex["event_type"] == target_type
                and ex["file_name"].lower() == ev_dict["file_name"].lower()
                and ex["src_path"] != ev_dict["src_path"]
                and abs(existing.received_at - event.received_at) <= _INTRA_USB_TIMEOUT
            ):
                return existing
        return None

    def _process_pending(self, force: bool = False):
        with self._lock:
            now = time.time()
            to_remove = []
            
            # STEP 1: Merge USB CREATED + MODIFIED (same path, 30s window)
            self._merge_usb_create_modify()
            
            # STEP 2: Check expired events for classification
            for pending in self._pending:
                if pending.state != "WAITING":
                    continue
                age = now - pending.received_at
                ev = pending.event_dict
                
                # Standalone RENAMED events: process immediately
                if ev["event_type"] == "RENAMED" and (force or age >= 0.5):
                    self._emit_standalone(pending)
                    to_remove.append(pending)
                    continue

                # Standalone MODIFIED events: process after 2.0s settle window
                if ev["event_type"] == "MODIFIED" and ev["watch_location"] == "USB":
                    has_create = any(
                        other.event_dict["event_type"] == "CREATED" 
                        and other.event_dict["src_path"] == ev["src_path"]
                        and other.state == "WAITING"
                        for other in self._pending
                    )
                    if not has_create and (force or age >= 2.0):
                        self._emit_standalone(pending)
                        to_remove.append(pending)
                    continue
                
                # USB CREATED: check if move_window expired
                if ev["watch_location"] == "USB" and ev["event_type"] == "CREATED":
                    if force or age >= pending.move_window:
                        # Check if there is an intra-USB DELETE partner
                        partner = self._find_intra_usb_partner(pending)
                        if partner is not None:
                            self._emit_intra_usb_move(partner, pending)
                            to_remove.append(pending)
                            to_remove.append(partner)
                            continue

                        # Move window expired with no cross-boundary partner found.
                        if not pending.fingerprint_started:
                            # Start fingerprint search now with stable data
                            self._start_fingerprint_search(pending)
                        
                        # Check fingerprint search result.
                        if force or pending.fingerprint_done:
                            # Search is complete - classify now
                            if pending.fingerprint_result is not None:
                                # File found on system -> COPY
                                self._emit_copy_sys_to_usb(
                                    pending, pending.fingerprint_result
                                )
                            else:
                                # File not found on system -> genuine CREATE
                                self._emit_standalone(pending)
                            to_remove.append(pending)
                        elif age >= pending.copy_delay:
                            # Search still running but max delay reached.
                            # Wait a bit more - search should finish soon.
                            # Give it 1 extra second beyond copy_delay.
                            if age >= pending.copy_delay + 1.0:
                                # Force check one more time
                                if pending.fingerprint_result is not None:
                                    self._emit_copy_sys_to_usb(
                                        pending, pending.fingerprint_result
                                    )
                                else:
                                    self._emit_standalone(pending)
                                to_remove.append(pending)
                
                # SYSTEM CREATED: check if move_window expired
                elif ev["watch_location"] == "SYSTEM" and ev["event_type"] == "CREATED":
                    if force or age >= pending.move_window:
                        # No USB DELETED partner found -> Check if it exists on USB
                        if self._emit_copy_usb_to_sys(pending):
                            to_remove.append(pending)
                        else:
                            # Not a USB copy, just an unrelated system file creation. Discard it.
                            to_remove.append(pending)
                
                # USB DELETED: check for intra-USB move
                elif ev["watch_location"] == "USB" and ev["event_type"] == "DELETED":
                    if force or age >= min(pending.move_window, _INTRA_USB_TIMEOUT):
                        # Look for a USB CREATED with same filename
                        partner = self._find_intra_usb_partner(pending)
                        if partner is not None:
                            self._emit_intra_usb_move(pending, partner)
                            to_remove.append(pending)
                            to_remove.append(partner)
                        elif age >= pending.copy_delay:
                            # No partner -> standalone DELETE
                            self._emit_standalone(pending)
                            to_remove.append(pending)
                
                # Catch-all: anything too old
                elif age >= pending.copy_delay * 2:
                    self._emit_standalone(pending)
                    to_remove.append(pending)
            
            for p in to_remove:
                if p in self._pending:
                    self._pending.remove(p)

    def _classify_pair(self, ev_dest_pending, ev_src_pending):
        """
        Immediately classify a MOVE pair.
        Called when BOTH events are in the buffer simultaneously.
        """
        ev_dest = ev_dest_pending.event_dict
        ev_src = ev_src_pending.event_dict
        
        # Ensure correct dest/src assignment
        if ev_dest["event_type"] != "CREATED":
            ev_dest, ev_src = ev_src, ev_dest
        
        direction = (
            "SYSTEM_TO_USB" if ev_src["watch_location"] == "SYSTEM"
            else "USB_TO_SYSTEM"
        )
        
        # COPY vs MOVE: source event type is the ground truth
        # DELETED on source = MOVE, anything else = COPY
        src_path = ev_src["src_path"]
        if ev_src["event_type"] == "DELETED":
            operation = "MOVE"
        else:
            try:
                operation = "COPY" if os.path.exists(src_path) else "MOVE"
            except Exception:
                operation = "COPY"
        
        enriched = ev_dest.copy()
        enriched["operation"] = operation
        enriched["direction"] = direction
        enriched["src_path"] = src_path
        enriched["dst_path"] = ev_dest["src_path"]
        
        # Mark both as classified
        ev_dest_pending.state = "PAIRED"
        ev_src_pending.state = "PAIRED"
        
        # If it's a COPY, add to reclassification buffer
        # (in case SYSTEM DELETED arrives late)
        if operation == "COPY":
            with self._copies_lock:
                self._recent_copies.append({
                    "event": enriched,
                    "filename": ev_dest.get("file_name", "").lower(),
                    "classified_at": time.time()
                })
        
        self._queue_write(enriched)

    def _reclassification_monitor(self):
        """
        Watches for late SYSTEM DELETED events that arrive after
        a COPY was already classified. If found, reclassifies to MOVE
        and updates the database record.
        
        This handles the edge case of slow/loaded systems where
        the DELETED event arrives more than 3 seconds after the paste.
        Window: 8 seconds after COPY classification.
        """
        while not self._stop_event.is_set():
            with self._lock:
                # Check pending for any SYSTEM DELETED
                sys_deletes = [
                    p for p in self._pending
                    if p.event_dict["watch_location"] == "SYSTEM"
                    and p.event_dict["event_type"] == "DELETED"
                ]
            
            if sys_deletes:
                with self._copies_lock:
                    now = time.time()
                    for del_pending in sys_deletes:
                        del_name = del_pending.event_dict.get(
                            "file_name", ""
                        ).lower()
                        for copy_record in self._recent_copies:
                            if (copy_record["filename"] == del_name and
                                now - copy_record["classified_at"] <= 8.0):
                                # Found a match - reclassify COPY -> MOVE
                                copy_record["event"]["operation"] = "MOVE"
                                # Update DB record
                                self._update_db_operation(
                                    copy_record["event"], "MOVE"
                                )
                                self._recent_copies.remove(copy_record)
                                with self._lock:
                                    if del_pending in self._pending:
                                        self._pending.remove(del_pending)
                                break
                    
                    # Clean up old copy records
                    cutoff = now - 10.0
                    self._recent_copies = [
                        r for r in self._recent_copies
                        if r["classified_at"] > cutoff
                    ]
            
            time.sleep(0.2)

    def _db_writer_thread(self):
        """
        Dedicated thread for database writes.
        Reads from _write_queue and writes to SQLite.
        The correlator never blocks on DB I/O.
        After writing, broadcasts to SSE clients.
        """
        while not self._stop_event.is_set():
            try:
                event = self._write_queue.get(timeout=0.5)
                # Write to DB
                self._callback(event)
                
                # Broadcast to SSE
                if self._sse_callback:
                    try:
                        self._sse_callback(event)
                    except Exception as e:
                        print(f"[SSE] callback error: {e}")
                else:
                    try:
                        sse_broadcast_from_thread(event)
                    except Exception as e:
                        print(f"[SSE] broadcast_from_thread error: {e}")
                        
                # Check alerts
                if self._alert_engine:
                    self._alert_engine.check(event)
            except queue.Empty:
                continue

    def _queue_write(self, event_dict):
        """Non-blocking - just puts event on queue and returns instantly."""
        event_dict.pop("received_at", None)
        self._write_queue.put(event_dict)

    def _update_db_operation(self, event, new_operation):
        """
        Update the operation field of a recently written DB record.
        Used by reclassification monitor to fix COPY -> MOVE.
        Find by file_name + event_time, update operation column.
        """
        from db.database import update_event_operation
        update_event_operation(
            file_name=event.get("file_name"),
            event_time=event.get("event_time"),
            new_operation=new_operation
        )

    # Helper methods:

    def _emit_copy_sys_to_usb(self, pending: PendingEvent, source_path: str) -> None:
        ev = pending.event_dict
        enriched = ev.copy()
        enriched["operation"] = "COPY"
        enriched["direction"] = "SYSTEM_TO_USB"
        enriched["src_path"] = source_path
        enriched["dst_path"] = ev["src_path"]
        
        size_str = _fmt_size(enriched.get("file_size_bytes"))
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* COPY  | SYSTEM -> USB          | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        
        # Add to reclassification buffer (in case SYSTEM DELETED arrives late)
        with self._copies_lock:
            self._recent_copies.append({
                "event": enriched,
                "filename": ev.get("file_name", "").lower(),
                "classified_at": time.time()
            })
            
        pending.state = "CLASSIFIED"
        self._queue_write(enriched)

    def _emit_copy_usb_to_sys(self, pending: PendingEvent) -> bool:
        ev = pending.event_dict
        
        # Find the USB drive path to search
        usb_root = None
        try:
            from db.database import get_device
            device_info = get_device(ev["session_id"])
            if device_info and device_info.get("drive_letter"):
                usb_root = device_info["drive_letter"] + "\\"
        except Exception:
            pass
            
        source_path = None
        if usb_root:
            source_path = _search_for_file_on_usb(
                filename=ev["file_name"],
                size_bytes=ev.get("file_size_bytes"),
                file_hash=ev.get("file_hash"),
                root_folder=usb_root,
            )
            
        if source_path is None:
            # If we cannot find a matching file on the USB drive, and there was no USB DELETED event
            # (which would make it a MOVE), then this file creation on the SYSTEM drive has NOTHING 
            # to do with the pendrive. It is an unrelated background task. Discard it!
            return False
            
        enriched = ev.copy()
        enriched["operation"] = "COPY"
        enriched["direction"] = "USB_TO_SYSTEM"
        enriched["src_path"] = source_path
        enriched["dst_path"] = ev["src_path"]
        
        size_str = _fmt_size(enriched.get("file_size_bytes"))
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* COPY  | USB -> SYSTEM          | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        
        pending.state = "CLASSIFIED"
        self._queue_write(enriched)
        return True

    def _emit_intra_usb_move(self, deleted_pending: PendingEvent, created_pending: PendingEvent) -> None:
        del_ev = deleted_pending.event_dict
        cre_ev = created_pending.event_dict
        
        enriched = cre_ev.copy()
        enriched["operation"] = "MOVE"
        enriched["direction"] = "ON_USB"
        enriched["src_path"] = del_ev["src_path"]
        enriched["dst_path"] = cre_ev["src_path"]
        
        size_str = _fmt_size(enriched.get("file_size_bytes"))
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* MOVE  | ON USB (relocated)      | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        
        deleted_pending.state = "PAIRED"
        created_pending.state = "PAIRED"
        self._queue_write(enriched)

    def _emit_standalone(self, pending: PendingEvent) -> None:
        ev = pending.event_dict
        if ev["watch_location"] == "SYSTEM":
            pending.state = "CLASSIFIED"
            return
            
        op_map = {
            "CREATED":  "CREATE",
            "DELETED":  "DELETE",
            "MODIFIED": "MODIFY",
            "RENAMED":  "RENAME",
        }
        operation = op_map.get(ev["event_type"], ev["event_type"])
        enriched = ev.copy()
        enriched["operation"] = operation
        enriched["direction"] = "ON_USB"
        
        size_str = _fmt_size(enriched.get("file_size_bytes"))
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* {operation:<6} | {'ON USB':<13} | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        
        pending.state = "CLASSIFIED"
        self._queue_write(enriched)