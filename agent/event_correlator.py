"""
agent/event_correlator.py  (FIXED v4)
======================================

Fixes applied on top of v3:
  BUG 4 — COPY (system→USB) always classified as CREATE ON_USB:
           Windows fires zero system-side events for a COPY operation,
           so the correlator never finds a cross-boundary pair and the
           USB CREATED event times out as a standalone CREATE ON_USB.

           FIX: After the 30-second CREATED+MODIFIED merge window settles,
           before emitting a standalone USB CREATE, we run a fingerprint
           search over the system_folders already being watched.
           We look for a file matching BOTH filename AND size (and hash
           if available). If found → classify as COPY SYSTEM→USB.
           If not found → genuine CREATE ON_USB.

           Search scope is ONLY the folders passed to EventCorrelator
           (same list FileWatcher already monitors — Desktop, Documents,
           Downloads, local drives up to 2 levels deep).  This is fast
           (milliseconds) because the scope is small and bounded.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

_PAIR_TIMEOUT        = 35.0   # seconds before giving up on cross-boundary pair
_INTRA_USB_TIMEOUT   = 5.0    # seconds window for intra-USB DELETE+CREATE → MOVE
_COPY_SETTLE_WINDOW  = 10.0   # seconds — wait for CREATED+MODIFIEDs to merge (reduced for fast copy settle)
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


def _search_for_file(
    filename: str,
    size_bytes: Optional[int],
    file_hash: Optional[str],
    system_folders: List[str],
    max_depth: int = _FINGERPRINT_DEPTH,
) -> Optional[str]:
    """
    Walk system_folders (up to max_depth levels) looking for a file whose
    name matches `filename` AND whose size is within 10 KB of `size_bytes`.
    If `file_hash` is provided, also verify the hash as a tiebreaker.

    Returns the full path of the matching file, or None if not found.

    Why size tolerance of 10 KB?
      Filesystem metadata overhead can add a few bytes when a file lands
      on FAT32/exFAT (USB) vs NTFS (system).  10 KB is conservative enough
      to catch real copies while avoiding false positives between similarly-
      named files of very different sizes.
    """
    SIZE_TOLERANCE = 10 * 1024  # 10 KB

    for root_folder in system_folders:
        root_folder = os.path.normcase(os.path.abspath(root_folder))
        if not os.path.isdir(root_folder):
            continue

        for dirpath, dirnames, filenames in os.walk(root_folder):
            # Enforce depth limit — prune subdirs beyond max_depth
            current_depth = len(
                Path(os.path.relpath(dirpath, root_folder)).parts
            )
            if current_depth >= max_depth:
                dirnames.clear()  # don't descend further

            for fname in filenames:
                if os.path.normcase(fname) != os.path.normcase(filename):
                    continue

                full_path = os.path.join(dirpath, fname)

                # Size check
                if size_bytes is not None:
                    try:
                        candidate_size = os.path.getsize(full_path)
                    except OSError:
                        continue
                    if abs(candidate_size - size_bytes) >= SIZE_TOLERANCE:
                        continue  # size mismatch — different file

                # Hash check (if we have one — stronger confirmation)
                if file_hash is not None:
                    try:
                        import hashlib
                        h = hashlib.sha256()
                        with open(full_path, "rb") as fh:
                            while chunk := fh.read(65536):
                                h.update(chunk)
                        if h.hexdigest() != file_hash:
                            continue  # hash mismatch
                    except Exception:
                        # Can't read the file right now — skip hash check,
                        # size match alone is sufficient evidence
                        pass

                return full_path  # ✓ match found

    return None  # no match


class EventCorrelator:

    def __init__(
        self,
        db_write_callback: Callable[[Dict[str, Any]], None],
        alert_engine=None,
        system_folders: Optional[List[str]] = None,   # NEW in v4
    ):
        self._callback       = db_write_callback
        self._alert_engine   = alert_engine
        self._system_folders = system_folders or []   # used for COPY fingerprinting
        self.pending: List[Dict[str, Any]] = []
        self._lock           = threading.Lock()
        self._stop_event     = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._correlation_loop,
            daemon=True,
            name="EventCorrelatorThread",
        )
        self._thread.start()
        logger.info("EventCorrelator started.")
        print("[EventCorrelator] Started.")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._flush(force=True)
        logger.info("EventCorrelator stopped.")
        print("[EventCorrelator] Stopped.")

    def receive_event(self, event_dict: Dict[str, Any]) -> None:
        """FileWatcher calls this for every raw event."""
        event_dict["received_at"] = time.time()
        with self._lock:
            self.pending.append(event_dict)

    # ------------------------------------------------------------------
    # Background loop
    # ------------------------------------------------------------------

    def _correlation_loop(self) -> None:
        while not self._stop_event.is_set():
            self._flush(force=False)
            time.sleep(0.5)

    # ------------------------------------------------------------------
    # Master flush — all pairing logic lives here
    # ------------------------------------------------------------------

    def _flush(self, force: bool = False) -> None:
        with self._lock:
            now       = time.time()
            to_remove = set()

            # ----------------------------------------------------------
            # STEP 1 — Merge USB CREATED + its MODIFIED events into one.
            #
            # Windows fires CREATED then repeated MODIFIEDs while writing.
            # Absorb all MODIFIEDs into the CREATED so the correlator sees
            # a single clean CREATED with the final size and hash.
            # Window: 30 seconds (large files over USB 2.0 can take longer).
            # ----------------------------------------------------------
            for i, ev_a in enumerate(self.pending):
                if i in to_remove:
                    continue
                if ev_a["event_type"] != "CREATED" or ev_a["watch_location"] != "USB":
                    continue
                for j, ev_b in enumerate(self.pending):
                    if j <= i or j in to_remove:
                        continue
                    if (
                        ev_b["event_type"] == "MODIFIED"
                        and ev_b["watch_location"] == "USB"
                        and ev_b["src_path"] == ev_a["src_path"]
                        and (ev_b["received_at"] - ev_a["received_at"]) <= _COPY_SETTLE_WINDOW
                    ):
                        if ev_b.get("file_size_bytes") is not None:
                            ev_a["file_size_bytes"] = ev_b["file_size_bytes"]
                        if ev_b.get("file_hash") is not None:
                            ev_a["file_hash"] = ev_b["file_hash"]
                        ev_a["received_at"] = max(
                            ev_a["received_at"], ev_b["received_at"]
                        )
                        to_remove.add(j)

            # ----------------------------------------------------------
            # STEP 1B — Coalesce standalone USB MODIFIED events.
            #
            # If there are multiple MODIFIED events in the queue for the same
            # file path (and no CREATED event is active for it), merge them
            # into the first one, keeping the most recent received_at time
            # and final file size.
            # ----------------------------------------------------------
            for i, ev_a in enumerate(self.pending):
                if i in to_remove:
                    continue
                if ev_a["event_type"] != "MODIFIED" or ev_a["watch_location"] != "USB":
                    continue
                has_create = any(
                    other["event_type"] == "CREATED" and other["src_path"] == ev_a["src_path"]
                    for other in self.pending
                )
                if has_create:
                    continue  # Step 1 will handle absorption into CREATED
                
                for j, ev_b in enumerate(self.pending):
                    if j <= i or j in to_remove:
                        continue
                    if (
                        ev_b["event_type"] == "MODIFIED"
                        and ev_b["src_path"] == ev_a["src_path"]
                    ):
                        if ev_b.get("file_size_bytes") is not None:
                            ev_a["file_size_bytes"] = ev_b["file_size_bytes"]
                        if ev_b.get("file_hash") is not None:
                            ev_a["file_hash"] = ev_b["file_hash"]
                        ev_a["received_at"] = max(
                            ev_a["received_at"], ev_b["received_at"]
                        )
                        to_remove.add(j)

            # ----------------------------------------------------------
            # STEP 1C — Coalesce duplicate CREATED events.
            #
            # Windows Explorer sometimes fires multiple CREATED events for the
            # same destination file during a copy. Merge them into a single CREATED event.
            # ----------------------------------------------------------
            for i, ev_a in enumerate(self.pending):
                if i in to_remove:
                    continue
                if ev_a["event_type"] != "CREATED":
                    continue
                for j, ev_b in enumerate(self.pending):
                    if j <= i or j in to_remove:
                        continue
                    if (
                        ev_b["event_type"] == "CREATED"
                        and ev_b["src_path"] == ev_a["src_path"]
                    ):
                        if ev_b.get("file_size_bytes") is not None:
                            ev_a["file_size_bytes"] = ev_b["file_size_bytes"]
                        if ev_b.get("file_hash") is not None:
                            ev_a["file_hash"] = ev_b["file_hash"]
                        ev_a["received_at"] = max(
                            ev_a["received_at"], ev_b["received_at"]
                        )
                        to_remove.add(j)

            # ----------------------------------------------------------
            # STEP 2 — Cross-boundary pairing (SYSTEM ↔ USB).
            #
            # Only pairs events where BOTH sides fired an event.
            # MOVE (cut-paste): SYSTEM fires DELETED + USB fires CREATED.
            # This step handles that case correctly.
            # COPY (copy-paste): SYSTEM fires NOTHING → never pairs here.
            #   That case is handled in Step 4 via fingerprint search.
            # ----------------------------------------------------------
            for i, ev_a in enumerate(self.pending):
                if i in to_remove:
                    continue
                for j, ev_b in enumerate(self.pending):
                    if j == i or j in to_remove:
                        continue
                    if self._is_cross_pair(ev_a, ev_b):
                        self._handle_cross_pair(ev_a, ev_b)
                        to_remove.add(i)
                        to_remove.add(j)
                        break

            # ----------------------------------------------------------
            # STEP 3 — Intra-USB move detection.
            #
            # A file moved between folders on the same USB drive fires as
            # DELETE (old path) + CREATE (new path).  Detect this and emit
            # a single MOVE ON_USB event.
            # Only consider DELETEs aged >= _INTRA_USB_TIMEOUT to ensure
            # they had enough time to find a cross-boundary pair first.
            # ----------------------------------------------------------
            usb_deletes = [
                (i, ev) for i, ev in enumerate(self.pending)
                if i not in to_remove
                and ev["watch_location"] == "USB"
                and ev["event_type"] == "DELETED"
                and (now - ev["received_at"]) >= _INTRA_USB_TIMEOUT
            ]
            usb_creates = [
                (j, ev) for j, ev in enumerate(self.pending)
                if j not in to_remove
                and ev["watch_location"] == "USB"
                and ev["event_type"] == "CREATED"
            ]
            for i, ev_del in usb_deletes:
                for j, ev_cre in usb_creates:
                    if i == j or j in to_remove:
                        continue
                    if ev_del["file_name"] != ev_cre["file_name"]:
                        continue
                    if ev_del["src_path"] == ev_cre["src_path"]:
                        continue  # same path = not a move
                    if abs(ev_del["received_at"] - ev_cre["received_at"]) > _INTRA_USB_TIMEOUT:
                        continue
                    # ✓ Intra-USB move confirmed
                    enriched              = ev_cre.copy()
                    enriched["operation"] = "MOVE"
                    enriched["direction"] = "ON_USB"
                    enriched["src_path"]  = ev_del["src_path"]
                    enriched["dst_path"]  = ev_cre["src_path"]
                    size_str = _fmt_size(enriched.get("file_size_bytes"))
                    _safe_print_event(
                        f"[{enriched.get('event_time','')[-8:]}] "
                        f"* MOVE  | ON USB (relocated)      | "
                        f"{enriched.get('file_name',''):<35} | {size_str}"
                    )
                    self._write_event(enriched)
                    to_remove.add(i)
                    to_remove.add(j)
                    break

            # ----------------------------------------------------------
            # STEP 4 — Flush aged unpaired events.
            #
            # For USB CREATED events that timed out without finding a
            # cross-boundary pair (Step 2), we now do a fingerprint search
            # over system_folders.
            #
            # Why wait for _COPY_SETTLE_WINDOW (30s) before searching?
            #   We need the file to be fully written to USB before we can
            #   compare its final size/hash against the system source.
            #   Step 1 keeps absorbing MODIFIEDs during this window, so
            #   ev["file_size_bytes"] and ev["file_hash"] are final by the
            #   time we reach here.
            #
            # Decision tree for an aged USB CREATED:
            #   ├─ fingerprint match found in system_folders
            #   │     → COPY SYSTEM→USB  ✓
            #   └─ no match
            #         → genuine CREATE ON_USB  ✓
            #
            # All other aged events (DELETED, MODIFIED, RENAMED on USB,
            # or any orphaned SYSTEM event) fall through to the normal
            # standalone handler.
            # ----------------------------------------------------------
            for i, ev in enumerate(self.pending):
                if i in to_remove:
                    continue
                
                # Age/settle thresholds depend on the event type:
                #   - RENAMED: instantaneous, flush immediately (0.5s).
                #   - MODIFIED (standalone): flush after 5.0s of idle time (no updates).
                #   - All other events (CREATED, DELETED): wait for copy settle window (10.0s).
                is_ready = False
                age = now - ev["received_at"]
                if force:
                    is_ready = True
                elif ev["event_type"] == "RENAMED":
                    is_ready = True
                elif ev["event_type"] == "MODIFIED":
                    has_active_create = any(
                        other["event_type"] == "CREATED" and other["src_path"] == ev["src_path"]
                        for other in self.pending
                    )
                    if not has_active_create:
                        is_ready = (age >= 5.0)  # 5 seconds of idle time since last modify
                else:
                    is_ready = (age >= _COPY_SETTLE_WINDOW)

                if not is_ready:
                    continue

                # ---- COPY detection for aged USB CREATED events ----
                if (
                    ev["watch_location"] == "USB"
                    and ev["event_type"] == "CREATED"
                    and self._system_folders
                    # Only search after the settle window so size/hash are final.
                    # On force-flush (shutdown) we search regardless.
                    and (force or age >= _COPY_SETTLE_WINDOW)
                ):
                    source_path = _search_for_file(
                        filename       = ev["file_name"],
                        size_bytes     = ev.get("file_size_bytes"),
                        file_hash      = ev.get("file_hash"),
                        system_folders = self._system_folders,
                    )
                    if source_path is not None:
                        # Source file found on system → this was a COPY
                        enriched              = ev.copy()
                        enriched["operation"] = "COPY"
                        enriched["direction"] = "SYSTEM_TO_USB"
                        enriched["src_path"]  = source_path
                        enriched["dst_path"]  = ev["src_path"]
                        size_str = _fmt_size(enriched.get("file_size_bytes"))
                        _safe_print_event(
                            f"[{enriched.get('event_time','')[-8:]}] "
                            f"* COPY  | SYSTEM -> USB          | "
                            f"{enriched.get('file_name',''):<35} | {size_str}"
                        )
                        self._write_event(enriched)
                        to_remove.add(i)
                        continue  # handled — skip standalone path below

                # ---- COPY detection for aged SYSTEM CREATED events ----
                elif (
                    ev["watch_location"] == "SYSTEM"
                    and ev["event_type"] == "CREATED"
                    and (force or age >= _COPY_SETTLE_WINDOW)
                ):
                    from db.database import get_device
                    device_info = get_device(ev["session_id"])
                    if device_info and device_info.get("drive_letter"):
                        usb_root = device_info["drive_letter"]
                        source_path = _search_for_file(
                            filename       = ev["file_name"],
                            size_bytes     = ev.get("file_size_bytes"),
                            file_hash      = ev.get("file_hash"),
                            system_folders = [usb_root],
                        )
                        if source_path is not None:
                            # Source file found on USB → this was a USB_TO_SYSTEM COPY
                            enriched              = ev.copy()
                            enriched["operation"] = "COPY"
                            enriched["direction"] = "USB_TO_SYSTEM"
                            enriched["src_path"]  = source_path
                            enriched["dst_path"]  = ev["src_path"]
                            size_str = _fmt_size(enriched.get("file_size_bytes"))
                            _safe_print_event(
                                f"[{enriched.get('event_time','')[-8:]}] "
                                f"* COPY  | USB -> SYSTEM          | "
                                f"{enriched.get('file_name',''):<35} | {size_str}"
                            )
                            self._write_event(enriched)
                            to_remove.add(i)
                            continue  # handled — skip standalone path below

                # ---- All other aged events → standalone handler ----
                self._handle_standalone(ev)
                to_remove.add(i)

            # ----------------------------------------------------------
            # STEP 5 — Remove processed events (reverse order for safety)
            # ----------------------------------------------------------
            for idx in sorted(to_remove, reverse=True):
                if idx < len(self.pending):
                    del self.pending[idx]

    # ------------------------------------------------------------------
    # Cross-boundary pair helpers
    # ------------------------------------------------------------------

    def _is_cross_pair(self, ev_a: Dict, ev_b: Dict) -> bool:
        """
        True if ev_a + ev_b represent a cross-boundary transfer.

        Conditions:
          - One is USB, other is SYSTEM
          - One must be CREATED (destination file landing)
          - Other must be DELETED / CREATED / MODIFIED (source side)
          - Same filename
          - Within _PAIR_TIMEOUT of each other
          - File sizes compatible (if both known)
        """
        if ev_a["watch_location"] == ev_b["watch_location"]:
            return False

        if ev_a["event_type"] == "CREATED":
            ev_dest, ev_src = ev_a, ev_b
        elif ev_b["event_type"] == "CREATED":
            ev_dest, ev_src = ev_b, ev_a
        else:
            return False

        if ev_src["event_type"] not in ("DELETED", "CREATED", "MODIFIED"):
            return False

        if ev_dest["file_name"] != ev_src["file_name"]:
            return False

        if abs(ev_dest["received_at"] - ev_src["received_at"]) > _PAIR_TIMEOUT:
            return False

        size_d = ev_dest.get("file_size_bytes")
        size_s = ev_src.get("file_size_bytes")
        if size_d is not None and size_s is not None:
            if abs(size_d - size_s) >= 1024 * 10:
                return False

        return True

    def _handle_cross_pair(self, ev_a: Dict, ev_b: Dict) -> None:
        if ev_a["event_type"] == "CREATED":
            ev_dest, ev_src = ev_a, ev_b
        else:
            ev_dest, ev_src = ev_b, ev_a

        direction = (
            "SYSTEM_TO_USB"
            if ev_src["watch_location"] == "SYSTEM"
            else "USB_TO_SYSTEM"
        )

        src_path       = ev_src["src_path"]
        src_event_type = ev_src["event_type"]

        # DELETED on source = MOVE (cut-paste).
        # CREATED/MODIFIED on source = COPY (source untouched).
        if src_event_type == "DELETED":
            operation = "MOVE"
        else:
            try:
                operation = "COPY" if os.path.exists(src_path) else "MOVE"
            except Exception:
                operation = "COPY"

        enriched              = ev_dest.copy()
        enriched["operation"] = operation
        enriched["direction"] = direction
        enriched["src_path"]  = src_path
        enriched["dst_path"]  = ev_dest["src_path"]

        size_str = _fmt_size(enriched.get("file_size_bytes"))
        arrow    = "SYSTEM -> USB" if direction == "SYSTEM_TO_USB" else "USB    -> SYS"
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* {operation:<5} | {arrow:<13} | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        self._write_event(enriched)

    # ------------------------------------------------------------------
    # Standalone handler
    # ------------------------------------------------------------------

    def _handle_standalone(self, ev: Dict) -> None:
        if ev["watch_location"] == "SYSTEM":
            logger.debug(
                "Discarding orphaned SYSTEM event: %s %s",
                ev["event_type"], ev.get("file_name"),
            )
            return

        op_map = {
            "CREATED":  "CREATE",
            "DELETED":  "DELETE",
            "MODIFIED": "MODIFY",
            "RENAMED":  "RENAME",
        }
        operation             = op_map.get(ev["event_type"], ev["event_type"])
        enriched              = ev.copy()
        enriched["operation"] = operation
        enriched["direction"] = "ON_USB"

        size_str = _fmt_size(enriched.get("file_size_bytes"))
        _safe_print_event(
            f"[{enriched.get('event_time','')[-8:]}] "
            f"* {operation:<6} | {'ON USB':<13} | "
            f"{enriched.get('file_name',''):<35} | {size_str}"
        )
        self._write_event(enriched)

    # ------------------------------------------------------------------
    # Write + alert
    # ------------------------------------------------------------------

    def _write_event(self, event_dict: Dict) -> None:
        event_dict.pop("received_at", None)
        try:
            self._callback(event_dict)
        except Exception as exc:
            logger.error("Callback raised in EventCorrelator: %s", exc)
        if self._alert_engine is not None:
            try:
                self._alert_engine.check(event_dict)
            except Exception as exc:
                logger.error("AlertEngine.check raised: %s", exc)