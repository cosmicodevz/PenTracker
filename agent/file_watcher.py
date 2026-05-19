"""
agent/file_watcher.py
=====================
FileWatcher — monitors a mounted USB drive AND selected system folders
(Desktop, Documents, Downloads) using the watchdog library.

For every filesystem event it:
  1. Computes file size and SHA-256 hash (if the file is ≤ 500 MB)
  2. Debounces MODIFIED events (2-second window per path)
  3. Calls db_write_callback(event_dict) so the caller can persist it

Requires:
    pip install watchdog
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from watchdog.events import (
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileSystemEvent,
    FileSystemEventHandler,
)
from watchdog.observers import Observer

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_HASH_SIZE_LIMIT = 500 * 1024 * 1024   # 500 MB — skip hashing above this
_DEBOUNCE_SECONDS = 2.0                 # suppress duplicate MODIFIED events


# ---------------------------------------------------------------------------
# SHA-256 helper
# ---------------------------------------------------------------------------

def compute_file_hash(filepath: str) -> Optional[str]:
    """
    Return the SHA-256 hex digest of *filepath*.

    Reads in 64 KB chunks to keep memory usage flat for large files.
    Returns None silently if the file is locked, deleted, or otherwise
    inaccessible.
    """
    try:
        h = hashlib.sha256()
        with open(filepath, "rb") as fh:
            while chunk := fh.read(65536):
                h.update(chunk)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Helper — safe stat
# ---------------------------------------------------------------------------

def _safe_size(path: str) -> Optional[int]:
    """Return file size in bytes, or None if the file cannot be stat-ed."""
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Event handler
# ---------------------------------------------------------------------------

class PenDriveEventHandler(FileSystemEventHandler):
    """
    Watchdog event handler shared by both the USB observer and the system
    folder observer.

    Parameters
    ----------
    session_id:
        UUID of the current device session.
    usb_root:
        Normalised drive-root path (e.g. ``"E:\\"``).  Used to decide
        whether an event came from the USB drive (→ ``"USB"``) or a
        system folder (→ ``"SYSTEM"``).
    db_write_callback:
        Called with a completed event dict for every non-debounced event.
    """

    def __init__(
        self,
        session_id: str,
        usb_root: str,
        db_write_callback: Callable[[Dict], None],
        system_folders: List[str] = None,
    ) -> None:
        super().__init__()
        self._session_id = session_id
        self._usb_root = os.path.normcase(os.path.abspath(usb_root))
        self._callback = db_write_callback
        self._system_folders = [os.path.normcase(os.path.abspath(f)) for f in (system_folders or [])]
        self._username = os.environ.get("USERNAME") or os.environ.get("USER") or ""

        # Debounce state: {normalised_path: last_modified_time}
        self._debounce: Dict[str, float] = {}
        self.recent_creates: Dict[str, float] = {}
        self._debounce_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Watchdog overrides
    # ------------------------------------------------------------------

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory or self._is_too_deep_for_system(event.src_path):
            return
        
        with self._debounce_lock:
            self.recent_creates[os.path.normcase(event.src_path)] = time.time()
            
        self._emit("CREATED", event.src_path)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory or self._is_too_deep_for_system(event.src_path):
            return
        self._emit("DELETED", event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory or self._is_too_deep_for_system(event.src_path):
            return
            
        norm_path = os.path.normcase(event.src_path)
        with self._debounce_lock:
            # FIX A: Skip redundant MODIFY right after a CREATE
            if norm_path in self.recent_creates:
                if time.time() - self.recent_creates[norm_path] < 3.0:
                    return
        
        if self._is_debounced(event.src_path):
            return
        self._emit("MODIFIED", event.src_path)

    def on_moved(self, event: FileMovedEvent) -> None:
        if event.is_directory or self._is_too_deep_for_system(event.src_path):
            return
        self._emit("RENAMED", event.src_path, dst_path=event.dest_path)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _is_too_deep_for_system(self, path: str) -> bool:
        """
        Return True if path is a SYSTEM path AND is more than 2 levels deep
        from its watched root.
        """
        if self._watch_location(path) == "USB":
            return False  # USB is watched recursively without depth limit
            
        norm_path = os.path.normcase(os.path.abspath(path))
        min_depth = float('inf')
        
        # Find the closest system folder this belongs to
        for sf in self._system_folders:
            if norm_path.startswith(sf):
                try:
                    rel = os.path.relpath(norm_path, sf)
                    parts = Path(rel).parts
                    if len(parts) < min_depth:
                        min_depth = len(parts)
                except ValueError:
                    pass
                    
        return min_depth > 2

    def _is_debounced(self, path: str) -> bool:
        """
        Return True if a MODIFIED event for *path* was already fired within
        the last _DEBOUNCE_SECONDS.  Updates the timestamp if not debounced.
        """
        key = os.path.normcase(path)
        now = time.monotonic()
        with self._debounce_lock:
            last = self._debounce.get(key, 0.0)
            if now - last < _DEBOUNCE_SECONDS:
                return True
            self._debounce[key] = now
            return False

    def _watch_location(self, path: str) -> str:
        """Return "USB" if *path* lives on the USB drive, else "SYSTEM"."""
        norm = os.path.normcase(os.path.abspath(path))
        return "USB" if norm.startswith(self._usb_root) else "SYSTEM"

    def _emit(
        self,
        event_type: str,
        src_path: str,
        dst_path: Optional[str] = None,
    ) -> None:
        """Build the event dict and hand it to the callback."""
        # Determine direction
        location = self._watch_location(src_path)

        # For RENAMED events originating on USB but landing on system (or vice-versa)
        # re-compute location from dst_path if src is gone
        if dst_path:
            dst_loc = self._watch_location(dst_path)
            if location == "USB" and dst_loc == "SYSTEM":
                direction = "COPY_OUT"
            elif location == "SYSTEM" and dst_loc == "USB":
                direction = "COPY_IN"
            else:
                direction = "ON_DEVICE" if location == "USB" else "ON_SYSTEM"
        else:
            direction = "ON_DEVICE" if location == "USB" else "ON_SYSTEM"

        # Size & hash — only for files that currently exist
        size: Optional[int] = None
        file_hash: Optional[str] = None
        probe_path = dst_path if (dst_path and os.path.exists(dst_path)) else src_path

        if os.path.isfile(probe_path):
            size = _safe_size(probe_path)
            if size is not None and size <= _HASH_SIZE_LIMIT:
                file_hash = compute_file_hash(probe_path)

        event_dict = {
            "session_id": self._session_id,
            "event_time": datetime.utcnow().isoformat(),
            "event_type": event_type,
            "watch_location": location,
            "direction": direction,
            "src_path": src_path,
            "dst_path": dst_path,
            "file_name": os.path.basename(src_path),
            "file_size_bytes": size,
            "file_hash": file_hash,
            "username": self._username,
        }

        try:
            self._callback(event_dict)
        except Exception as exc:  # noqa: BLE001
            logger.error("db_write_callback raised: %s", exc, exc_info=True)


# ---------------------------------------------------------------------------
# FileWatcher
# ---------------------------------------------------------------------------

class FileWatcher:
    """
    Manages two watchdog Observers:

    * **USB observer** — watches the entire drive recursively.
    * **System observer** — watches each path in *system_folders*
      non-recursively (one level deep) to avoid massive event floods from
      sub-directories.

    Parameters
    ----------
    usb_path:
        Root path of the mounted USB volume, e.g. ``"E:\\\"``.
    session_id:
        UUID from the USBMonitor session that triggered this watcher.
    system_folders:
        List of absolute folder paths to watch (e.g. Desktop, Documents,
        Downloads).  Only the top level is watched.
    db_write_callback:
        Callable that receives a completed event dict.  Typically
        ``agent.event_logger.write_file_event``.
    """

    def __init__(
        self,
        usb_path: str,
        session_id: str,
        system_folders: List[str],
        db_write_callback: Callable[[Dict], None],
    ) -> None:
        self.usb_path = usb_path
        self.session_id = session_id
        self.system_folders = system_folders
        self._callback = db_write_callback

        self._handler = PenDriveEventHandler(
            session_id=session_id,
            usb_root=usb_path,
            db_write_callback=db_write_callback,
            system_folders=system_folders,
        )

        # Two separate Observer instances so we can apply different
        # recursive / non-recursive settings per schedule.
        self._usb_observer: Optional[Observer] = None
        self._sys_observer: Optional[Observer] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """
        Schedule both observers and start them.  Non-blocking — observers
        run in their own daemon threads internally.
        """
        # ---- USB observer (recursive) ------------------------------------
        self._usb_observer = Observer()
        if os.path.isdir(self.usb_path):
            self._usb_observer.schedule(
                self._handler,
                path=self.usb_path,
                recursive=True,
            )
            logger.info("FileWatcher started on %s  (recursive)", self.usb_path)
        else:
            logger.warning(
                "USB path %s does not exist — USB observer not scheduled.",
                self.usb_path,
            )

        # ---- System observer (recursive, but filtered by depth later) -------
        self._sys_observer = Observer()
        watched_any_system = False
        for folder in self.system_folders:
            if os.path.isdir(folder):
                self._sys_observer.schedule(
                    self._handler,
                    path=folder,
                    recursive=True,
                )
                logger.info("FileWatcher watching system folder: %s", folder)
                watched_any_system = True
            else:
                logger.warning("System folder not found, skipping: %s", folder)

        self._usb_observer.start()
        if watched_any_system:
            self._sys_observer.start()
        else:
            logger.warning("No valid system folders found — system observer not started.")

        # Print to terminal as the user explicitly requested
        print(f"[FileWatcher] Started on {self.usb_path}  |  session={self.session_id}")

    def stop(self) -> None:
        """
        Stop both observers and wait for their threads to finish.
        Safe to call even if start() was never called.
        """
        for obs, name in (
            (self._usb_observer, "USB"),
            (self._sys_observer, "System"),
        ):
            if obs is not None:
                try:
                    obs.stop()
                    obs.join(timeout=5)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("%s observer stop failed: %s", name, exc)

        print(f"[FileWatcher] Stopped  |  session={self.session_id}")
        logger.info("FileWatcher stopped for session %s", self.session_id)

    def is_alive(self) -> bool:
        """Return True if at least the USB observer is still running."""
        return (
            self._usb_observer is not None
            and self._usb_observer.is_alive()
        )
