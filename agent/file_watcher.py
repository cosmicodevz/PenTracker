"""
agent/file_watcher.py  (FIXED v3)
===================================

Changes from v2:
  - MODIFY suppression window after CREATE reduced to 1.0s.
    The correlator now absorbs all MODIFYs into the CREATED event
    internally, so the watcher should pass them all through rather
    than suppressing them — the correlator decides what to keep.
  - recent_creates cleanup retained (30s interval).
  - System folder watching: recursive=True, depth filter kept at 2.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from datetime import datetime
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

_HASH_SIZE_LIMIT   = 500 * 1024 * 1024   # 500 MB — skip hashing above this
_DEBOUNCE_SECONDS  = 1.0                  # MODIFIED debounce (per path)
_CREATE_SUPPRESS_S = 1.0                  # suppress MODIFY within 1s of CREATE
_CLEANUP_INTERVAL  = 30.0                 # purge recent_creates every 30s


def compute_file_hash(filepath: str) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(filepath, "rb") as fh:
            while chunk := fh.read(65536):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _safe_size(path: str) -> Optional[int]:
    try:
        return os.path.getsize(path)
    except OSError:
        return None


class PenDriveEventHandler(FileSystemEventHandler):

    def _normalize_path(self, path: str) -> str:
        try:
            return os.path.normcase(os.path.abspath(Path(path).resolve()))
        except Exception:
            return os.path.normcase(os.path.abspath(path))

    def __init__(
        self,
        session_id: str,
        usb_root: str,
        db_write_callback: Callable[[Dict], None],
        system_folders: List[str] = None,
    ) -> None:
        super().__init__()
        self._session_id     = session_id
        self._usb_root       = self._normalize_path(usb_root)
        self._callback       = db_write_callback
        self._system_folders = [
            self._normalize_path(f)
            for f in (system_folders or [])
        ]
        self._username = os.environ.get("USERNAME") or os.environ.get("USER") or ""

        self._debounce:      Dict[str, float] = {}
        self.recent_creates: Dict[str, float] = {}
        self._debounce_lock  = threading.Lock()
        self._last_cleanup   = time.time()

    # ------------------------------------------------------------------
    # Watchdog overrides
    # ------------------------------------------------------------------

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        norm = self._normalize_path(event.src_path)
        with self._debounce_lock:
            self.recent_creates[norm] = time.time()
            self._maybe_cleanup()
        self._emit("CREATED", event.src_path)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        norm = self._normalize_path(event.src_path)
        with self._debounce_lock:
            self.recent_creates.pop(norm, None)
        self._emit("DELETED", event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        if self._is_noise_path(event.src_path):
            return
        norm = self._normalize_path(event.src_path)
        with self._debounce_lock:
            created_at = self.recent_creates.get(norm)

        # Suppress MODIFY only within 1.5 seconds of a CREATE.
        if created_at is not None and (time.time() - created_at) < 1.5:
            return

        # For SYSTEM-side events we don't need MODIFY at all
        location = self._watch_location(event.src_path)
        if location == "SYSTEM":
            return

        # Filter out spurious/fake modifications where the file has not genuinely been written to.
        # Spurious events occur due to OS/Windows Explorer refreshes touching directories/metadata.
        # We only permit MODIFIED events if:
        # A) The file was recently created/moved (in self.recent_creates)
        # B) Or its actual disk mtime (Last Write Time) is very close to current time (<= 10 seconds).
        if created_at is None:
            try:
                mtime = os.path.getmtime(event.src_path)
                if abs(time.time() - mtime) > 10.0:
                    # modification time is old; discard spurious event
                    return
            except Exception:
                # If file is locked, inaccessible, or removed, discard the event immediately.
                # A genuine modification will fire a successful event once the write completes and the file is closed/unlocked.
                return

        if self._is_debounced(event.src_path):
            return

        self._emit("MODIFIED", event.src_path)

    def on_moved(self, event: FileMovedEvent) -> None:
        if event.is_directory:
            return
        norm_dest = self._normalize_path(event.dest_path)
        with self._debounce_lock:
            self.recent_creates[norm_dest] = time.time()
            self._maybe_cleanup()
        self._emit("RENAMED", event.src_path, dst_path=event.dest_path)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _maybe_cleanup(self) -> None:
        """Purge stale entries from recent_creates. Called under lock."""
        now = time.time()
        if now - self._last_cleanup < _CLEANUP_INTERVAL:
            return
        cutoff = now - 60.0
        stale  = [k for k, v in self.recent_creates.items() if v < cutoff]
        for k in stale:
            del self.recent_creates[k]
        self._last_cleanup = now

    _EXCLUDED_PATHS = [
        "\\appdata\\local\\temp",
        "\\appdata\\local\\google",
        "\\appdata\\local\\mozilla",
        "\\appdata\\local\\microsoft",
        "\\appdata\\roaming\\microsoft",
        "\\appdata\\local\\packages",
        "\\appdata\\locallow",
        "\\windows\\temp",
        "\\windows\\system32",
        "$recycle.bin",
        "system volume information",
        "\\.git\\",
        "\\node_modules\\",
        "\\__pycache__\\",
        "\\.venv\\",
        "\\venv\\",
        "\\cache\\",
        "\\gpucache\\",
        "\\code cache\\",
    ]

    def _is_too_deep_for_system(self, path: str) -> bool:
        """
        Renamed to avoid breaking existing calls.
        Now excludes known noisy system paths instead of
        limiting by depth.
        USB paths are never excluded.
        """
        if self._watch_location(path) == "USB":
            return False  # Never filter USB events

        norm = path.lower().replace('/', '\\')
        for excluded in self._EXCLUDED_PATHS:
            if excluded in norm:
                return True

        return False

    def _is_noise_path(self, path: str) -> bool:
        """Alias used by on_modified — same logic as _is_too_deep_for_system."""
        return self._is_too_deep_for_system(path)

    def _is_debounced(self, path: str) -> bool:
        key = self._normalize_path(path)
        now = time.monotonic()
        with self._debounce_lock:
            last = self._debounce.get(key, 0.0)
            if now - last < _DEBOUNCE_SECONDS:
                return True
            self._debounce[key] = now
            return False

    def _watch_location(self, path: str) -> str:
        norm = self._normalize_path(path)
        return "USB" if norm.startswith(self._usb_root) else "SYSTEM"

    def _emit(
        self,
        event_type: str,
        src_path:   str,
        dst_path:   Optional[str] = None,
    ) -> None:
        fname = os.path.basename(src_path)
        # Exclude system-generated files and temporary/metadata files
        if (
            fname.lower() in ("desktop.ini", "thumbs.db", ".ds_store")
            or fname.startswith("~$")
            or fname.startswith(".~")
            or fname.lower().endswith((".tmp", ".temp", ".part", ".crdownload", ".journal", ".sqlite-journal", ".db-journal", ".db-wal", ".db-shm"))
        ):
            return

        location = self._watch_location(src_path)

        size:      Optional[int] = None
        file_hash: Optional[str] = None
        probe_path = (
            dst_path
            if (dst_path and os.path.exists(dst_path))
            else src_path
        )
        if os.path.isfile(probe_path):
            size = _safe_size(probe_path)
            if size is not None and size <= _HASH_SIZE_LIMIT:
                file_hash = compute_file_hash(probe_path)

        event_dict = {
            "session_id":      self._session_id,
            "event_time":      datetime.now().isoformat(),
            "event_type":      event_type,
            "watch_location":  location,
            "src_path":        src_path,
            "dst_path":        dst_path,
            "file_name":       os.path.basename(src_path),
            "file_size_bytes": size,
            "file_hash":       file_hash,
            "username":        self._username,
        }

        try:
            self._callback(event_dict)
        except Exception as exc:
            logger.error("db_write_callback raised: %s", exc, exc_info=True)


class FileWatcher:

    def __init__(
        self,
        usb_path:          str,
        session_id:        str,
        system_folders:    List[str],
        db_write_callback: Callable[[Dict], None],
    ) -> None:
        self.usb_path       = usb_path
        self.session_id     = session_id
        self.system_folders = system_folders
        self._callback      = db_write_callback

        self._handler = PenDriveEventHandler(
            session_id        = session_id,
            usb_root          = usb_path,
            db_write_callback = db_write_callback,
            system_folders    = system_folders,
        )
        self._usb_observer: Optional[Observer] = None
        self._sys_observer: Optional[Observer] = None

    def start(self) -> None:
        self._usb_observer = Observer()
        if os.path.isdir(self.usb_path):
            self._usb_observer.schedule(
                self._handler, path=self.usb_path, recursive=True
            )
            logger.info("FileWatcher started on %s (recursive)", self.usb_path)
        else:
            logger.warning("USB path %s does not exist.", self.usb_path)

        self._sys_observer = Observer()
        watched_any = False
        for folder in self.system_folders:
            if os.path.isdir(folder):
                self._sys_observer.schedule(
                    self._handler, path=folder, recursive=True
                )
                logger.info("Watching system folder: %s", folder)
                watched_any = True
            else:
                logger.warning("System folder not found, skipping: %s", folder)

        self._usb_observer.start()
        if watched_any:
            self._sys_observer.start()
        else:
            logger.warning("No valid system folders — system observer not started.")

        print(f"[FileWatcher] Started on {self.usb_path} | session={self.session_id}")
        self._start_health_monitor()

    def _start_health_monitor(self) -> None:
        """
        Checks every 10 seconds if both observers are alive.
        If a watchdog observer dies (can happen on USB errors or 
        unexpected disconnects), automatically restarts it.
        Logs the restart so it can be investigated.
        """
        def monitor():
            while not self._stop_monitor.is_set():
                time.sleep(10)
                
                # Check USB observer
                if (self._usb_observer is not None and 
                    not self._usb_observer.is_alive() and
                    os.path.isdir(self.usb_path)):
                    logger.warning("USB observer died — restarting...")
                    try:
                        self._usb_observer = Observer()
                        self._usb_observer.schedule(
                            self._handler, 
                            path=self.usb_path, 
                            recursive=True
                        )
                        self._usb_observer.start()
                        logger.info("USB observer restarted successfully.")
                    except Exception as e:
                        logger.error("USB observer restart failed: %s", e)
                
                # Check system observer
                if (self._sys_observer is not None and 
                    not self._sys_observer.is_alive()):
                    logger.warning("System observer died — restarting...")
                    try:
                        self._sys_observer = Observer()
                        watched_any = False
                        for folder in self.system_folders:
                            if os.path.isdir(folder):
                                self._sys_observer.schedule(
                                    self._handler,
                                    path=folder,
                                    recursive=True
                                )
                                watched_any = True
                        if watched_any:
                            self._sys_observer.start()
                            logger.info("System observer restarted successfully.")
                    except Exception as e:
                        logger.error("System observer restart failed: %s", e)
        
        self._stop_monitor = threading.Event()
        self._health_thread = threading.Thread(
            target=monitor, daemon=True, name="ObserverHealthMonitor"
        )
        self._health_thread.start()

    def stop(self) -> None:
        if hasattr(self, "_stop_monitor"):
            self._stop_monitor.set()
        for obs, name in (
            (self._usb_observer, "USB"),
            (self._sys_observer, "System"),
        ):
            if obs is not None:
                try:
                    obs.stop()
                    obs.join(timeout=5)
                except Exception as exc:
                    logger.warning("%s observer stop failed: %s", name, exc)
        print(f"[FileWatcher] Stopped | session={self.session_id}")

    def is_alive(self) -> bool:
        return (
            self._usb_observer is not None
            and self._usb_observer.is_alive()
        )