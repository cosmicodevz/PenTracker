"""
agent/event_correlator.py
=========================
EventCorrelator — buffers raw file events from FileWatcher and correlates them
to determine the true operation (COPY, MOVE, DELETE, RENAME, MODIFY, CREATE)
and direction (SYSTEM_TO_USB, USB_TO_SYSTEM, ON_USB).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

class EventCorrelator:
    """
    Receives raw file events and correlates pairs of events to detect
    cross-device COPY or MOVE operations. Standalone events are identified
    as local operations (CREATE, DELETE, MODIFY, RENAME).
    """
    def __init__(
        self,
        db_write_callback: Callable[[Dict[str, Any]], None],
        alert_engine=None,
    ):
        self._callback = db_write_callback
        self._alert_engine = alert_engine
        self.pending: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start the background correlation thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._correlation_loop,
            daemon=True,
            name="EventCorrelatorThread"
        )
        self._thread.start()
        logger.info("EventCorrelator started.")

    def stop(self) -> None:
        """Stop the background correlation thread."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        
        # Flush remaining pending events
        self._flush_pending(force=True)
        logger.info("EventCorrelator stopped.")

    def receive_event(self, event_dict: Dict[str, Any]) -> None:
        """Called by FileWatcher to inject a raw event."""
        event_dict["received_at"] = time.time()
        with self._lock:
            self.pending.append(event_dict)

    def _correlation_loop(self) -> None:
        while not self._stop_event.is_set():
            self._flush_pending(force=False)
            time.sleep(0.5)

    def _flush_pending(self, force: bool = False) -> None:
        with self._lock:
            now = time.time()
            to_remove = []
            
            # First, handle FIX F: Merge CREATED + MODIFIED on same path
            i = 0
            while i < len(self.pending):
                ev_a = self.pending[i]
                if ev_a["event_type"] == "CREATED" and ev_a["watch_location"] == "USB":
                    for j in range(i + 1, len(self.pending)):
                        ev_b = self.pending[j]
                        if ev_b["event_type"] == "MODIFIED" and ev_b["watch_location"] == "USB":
                            if ev_a["src_path"] == ev_b["src_path"]:
                                if abs(ev_b["received_at"] - ev_a["received_at"]) <= 3.0:
                                    # Merge: use CREATED time, but MODIFIED size/hash
                                    ev_a["file_size_bytes"] = ev_b.get("file_size_bytes")
                                    ev_a["file_hash"] = ev_b.get("file_hash")
                                    to_remove.append(ev_b)
                i += 1

            i = 0
            while i < len(self.pending):
                ev_a = self.pending[i]
                if ev_a in to_remove:
                    i += 1
                    continue
                
                # Check if this event has aged enough to be evaluated
                age = now - ev_a["received_at"]
                if not force and age < 10.0:
                    i += 1
                    continue
                
                matched = False
                for j in range(i + 1, len(self.pending)):
                    ev_b = self.pending[j]
                    if ev_b in to_remove:
                        continue
                    
                    if self._is_copy_or_move_pair(ev_a, ev_b):
                        self._handle_pair(ev_a, ev_b)
                        to_remove.append(ev_a)
                        to_remove.append(ev_b)
                        matched = True
                        break
                    elif self._is_copy_or_move_pair(ev_b, ev_a):
                        self._handle_pair(ev_b, ev_a)
                        to_remove.append(ev_a)
                        to_remove.append(ev_b)
                        matched = True
                        break
                
                if not matched:
                    self._handle_standalone(ev_a)
                    to_remove.append(ev_a)
                        
                i += 1
                
            for ev in to_remove:
                if ev in self.pending:
                    self.pending.remove(ev)

    def _is_copy_or_move_pair(self, ev_a: Dict, ev_b: Dict) -> bool:
        """
        Check if ev_a and ev_b form a source+destination pair.
        One must be the CREATED event on the destination, the other must be 
        DELETED, CREATED, or MODIFIED on the source.
        """
        if ev_a["watch_location"] == ev_b["watch_location"]:
            return False
            
        if ev_a["event_type"] == "CREATED":
            cre_ev = ev_a
            other_ev = ev_b
        elif ev_b["event_type"] == "CREATED":
            cre_ev = ev_b
            other_ev = ev_a
        else:
            return False
            
        if other_ev["event_type"] not in ("DELETED", "CREATED", "MODIFIED"):
            return False
            
        if cre_ev["file_name"] == other_ev["file_name"]:
            if abs(cre_ev["received_at"] - other_ev["received_at"]) <= 8.0:
                size_cre = cre_ev.get("file_size_bytes")
                size_other = other_ev.get("file_size_bytes")
                if size_cre is None or size_other is None or abs(size_cre - size_other) < 1024:
                    return True
        return False

    def _handle_pair(self, ev_a: Dict, ev_b: Dict) -> None:
        """Handle a matched pair (COPY or MOVE)."""
        if ev_a["event_type"] == "CREATED":
            ev_cre = ev_a
            ev_src = ev_b
        else:
            ev_cre = ev_b
            ev_src = ev_a
            
        if ev_src["watch_location"] == "SYSTEM" and ev_cre["watch_location"] == "USB":
            direction = "SYSTEM_TO_USB"
        else:
            direction = "USB_TO_SYSTEM"
            
        src_path = ev_src["src_path"]
        
        # FIX E: Check if source still exists after the full 8+ second window
        try:
            if os.path.exists(src_path):
                operation = "COPY"
            else:
                operation = "MOVE"
        except Exception:
            operation = "COPY"  # Default to COPY if uncertain
            
        enriched = ev_cre.copy()
        enriched["operation"] = operation
        enriched["direction"] = direction
        enriched["src_path"] = src_path
        enriched["dst_path"] = ev_cre["src_path"]
        
        self._write_event(enriched)

    def _handle_standalone(self, ev: Dict) -> None:
        """Handle events that didn't form a pair within the timeout."""
        if ev["watch_location"] == "SYSTEM":
            # Discard orphaned SYSTEM events
            return
            
        # Standalone ON_USB events
        direction = "ON_USB"
        raw_type = ev["event_type"]
        if raw_type == "CREATED":
            operation = "CREATE"
        elif raw_type == "DELETED":
            operation = "DELETE"
        elif raw_type == "MODIFIED":
            operation = "MODIFY"
        elif raw_type == "RENAMED":
            operation = "RENAME"
        else:
            operation = raw_type
            
        enriched = ev.copy()
        enriched["operation"] = operation
        enriched["direction"] = direction
        
        self._write_event(enriched)

    def _write_event(self, event_dict: Dict) -> None:
        """Strip internal fields and write out, then run alert checks."""
        event_dict.pop("received_at", None)
        try:
            self._callback(event_dict)
        except Exception as exc:  # noqa: BLE001
            logger.error("Callback raised in EventCorrelator: %s", exc)
        if self._alert_engine is not None:
            try:
                self._alert_engine.check(event_dict)
            except Exception as exc:  # noqa: BLE001
                logger.error("AlertEngine.check raised: %s", exc)
