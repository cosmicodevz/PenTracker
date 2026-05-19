"""
agent/usb_monitor.py
====================
USBMonitor — detects USB mass-storage device connect / disconnect events
on Windows using the WMI library and records each session to the database.

Phase 2 + 3 addition
--------------------
On every DeviceArrival the monitor now also:
  - Resolves the current Windows username
  - Builds the system-folder watch list (Desktop, Documents, Downloads)
  - Starts an EventCorrelator and FileWatcher to track cross-device operations
On DeviceRemoval the corresponding FileWatcher and EventCorrelator are cleanly stopped.

Requirements
------------
  pip install wmi pywin32 watchdog

Usage
-----
    from agent.usb_monitor import USBMonitor

    def on_connect(session_id: str, drive_letter: str):
        print(f"USB connected: {drive_letter}  session={session_id}")

    def on_disconnect(session_id: str):
        print(f"USB disconnected: session={session_id}")

    monitor = USBMonitor(
        on_device_connected=on_connect,
        on_device_disconnected=on_disconnect,
    )
    monitor.start()   # blocks — run in a thread to keep the main loop free
"""

from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from agent.file_watcher import FileWatcher
    from agent.event_correlator import EventCorrelator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional imports — graceful fallback so the module can be imported on
# non-Windows systems (e.g. for unit-testing with mocks).
# ---------------------------------------------------------------------------
try:
    import wmi  # type: ignore
    import pythoncom  # type: ignore  (part of pywin32)
    _WMI_AVAILABLE = True
except ImportError:  # pragma: no cover
    wmi = None  # type: ignore
    pythoncom = None  # type: ignore
    _WMI_AVAILABLE = False
    logger.warning(
        "wmi / pythoncom not available — USBMonitor will run in stub mode."
    )


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------------------
# Low-level WMI helpers
# ---------------------------------------------------------------------------

def _query_disk_drive(c: "wmi.WMI", drive_letter: str) -> Dict[str, Optional[str | int]]:
    """
    Attempt to extract hardware metadata for the disk associated with
    *drive_letter* by chaining three WMI classes:

        Win32_LogicalDisk → Win32_LogicalDiskToPartition
                          → Win32_DiskPartition
                          → Win32_DiskDriveToDiskPartition
                          → Win32_DiskDrive

    Returns a dict with keys:
        serial_number, manufacturer, model, capacity_bytes, interface_type,
        vid, pid
    """
    info: Dict[str, Optional[str | int]] = {
        "serial_number": None,
        "manufacturer": None,
        "model": None,
        "capacity_bytes": None,
        "interface_type": None,
        "vid": None,
        "pid": None,
    }

    letter = drive_letter.rstrip("\\").rstrip("/")
    if not letter.endswith(":"):
        letter += ":"

    try:
        # ---- logical disk ------------------------------------------------
        logical_disks = c.Win32_LogicalDisk(DeviceID=letter)
        if not logical_disks:
            logger.debug("No Win32_LogicalDisk for %s", letter)
            return info

        # ---- logical → partition -----------------------------------------
        assocs = c.Win32_LogicalDiskToPartition()
        partition_id: Optional[str] = None
        for assoc in assocs:
            if assoc.Dependent and letter in assoc.Dependent:
                partition_id = assoc.Antecedent
                break

        if partition_id is None:
            logger.debug("No partition association for %s", letter)
            return info

        # Extract e.g. 'Disk #1, Partition #0' → disk_index = 1
        disk_index_match = re.search(r"Disk #(\d+)", str(partition_id))
        if not disk_index_match:
            return info
        disk_index = int(disk_index_match.group(1))

        # ---- disk drive --------------------------------------------------
        drives = c.Win32_DiskDrive(Index=disk_index)
        if not drives:
            logger.debug("No Win32_DiskDrive at index %s", disk_index)
            return info

        drive = drives[0]
        raw_serial = (drive.SerialNumber or "").strip()
        info["serial_number"] = raw_serial or None
        info["manufacturer"] = (drive.Manufacturer or "").strip() or None
        info["model"] = (drive.Model or "").strip() or None
        info["interface_type"] = (drive.InterfaceType or "").strip() or None

        try:
            info["capacity_bytes"] = int(drive.Size) if drive.Size else None
        except (TypeError, ValueError):
            pass

        # ---- extract VID / PID from PnPDeviceID --------------------------
        # Typical format: USBSTOR\DISK&VEN_...&PROD_...&REV_...\...
        # The PnPDeviceID on the parent USB controller contains VID_xxxx&PID_xxxx
        pnp_id = drive.PNPDeviceID or ""
        vid_match = re.search(r"VID_([0-9A-Fa-f]{4})", pnp_id)
        pid_match = re.search(r"PID_([0-9A-Fa-f]{4})", pnp_id)
        if vid_match:
            info["vid"] = vid_match.group(1).upper()
        if pid_match:
            info["pid"] = pid_match.group(1).upper()

        # Fall back to querying the parent USB device via Win32_USBControllerDevice
        if info["vid"] is None:
            info["vid"], info["pid"] = _query_usb_vid_pid(c, drive.PNPDeviceID)

    except Exception as exc:  # noqa: BLE001
        logger.warning("Error querying disk drive for %s: %s", letter, exc)

    return info


def _query_usb_vid_pid(
    c: "wmi.WMI", pnp_device_id: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """
    Walk Win32_USBControllerDevice to find the USB endpoint associated with
    *pnp_device_id* and extract VID / PID from its DeviceID.
    """
    if not pnp_device_id:
        return None, None
    try:
        for assoc in c.Win32_USBControllerDevice():
            dependent = assoc.Dependent or ""
            # Dependent looks like: USB\VID_0951&PID_1666\...
            if pnp_device_id.split("\\")[-1] in dependent:
                vid_m = re.search(r"VID_([0-9A-Fa-f]{4})", dependent)
                pid_m = re.search(r"PID_([0-9A-Fa-f]{4})", dependent)
                return (
                    vid_m.group(1).upper() if vid_m else None,
                    pid_m.group(1).upper() if pid_m else None,
                )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Win32_USBControllerDevice query failed: %s", exc)
    return None, None


def _query_volume(c: "wmi.WMI", drive_letter: str) -> Dict[str, Optional[str | int]]:
    """
    Query Win32_Volume for the volume label and capacity (cross-check).

    Returns dict with keys: volume_name, capacity_bytes (from volume).
    """
    letter = drive_letter.rstrip("\\").rstrip("/")
    if not letter.endswith(":"):
        letter += ":"
    result: Dict[str, Optional[str | int]] = {
        "volume_name": None,
        "capacity_bytes": None,
    }
    try:
        volumes = c.Win32_Volume(DriveLetter=letter)
        if volumes:
            vol = volumes[0]
            result["volume_name"] = (vol.Label or "").strip() or None
            try:
                result["capacity_bytes"] = int(vol.Capacity) if vol.Capacity else None
            except (TypeError, ValueError):
                pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("Error querying Win32_Volume for %s: %s", letter, exc)
    return result


# ---------------------------------------------------------------------------
# USBMonitor class
# ---------------------------------------------------------------------------

class USBMonitor:
    """
    Monitors USB mass-storage drive arrivals and removals using WMI.

    Parameters
    ----------
    on_device_connected:
        Callback invoked when a drive is mounted.
        Signature: ``(session_id: str, drive_letter: str) -> None``
    on_device_disconnected:
        Callback invoked when a drive is removed.
        Signature: ``(session_id: str) -> None``
    poll_interval_ms:
        How long (milliseconds) WMI blocks waiting for each event before
        re-checking the stop flag.  Lower values mean faster shutdown but
        slightly more CPU.
    """

    def __init__(
        self,
        on_device_connected: Optional[Callable[[str, str], None]] = None,
        on_device_disconnected: Optional[Callable[[str], None]] = None,
        poll_interval_ms: int = 2000,
        alert_engine=None,
    ) -> None:
        self._on_connected = on_device_connected
        self._on_disconnected = on_device_disconnected
        self._poll_ms = poll_interval_ms
        self._alert_engine = alert_engine
        self._stop_event = threading.Event()

        # Map drive_letter → session_id so we can match disconnect events
        self._active_sessions: Dict[str, str] = {}
        # Map session_id → FileWatcher so we can stop it on disconnect
        self._active_watchers: Dict[str, "FileWatcher"] = {}
        # Map session_id → EventCorrelator so we can stop it on disconnect
        self._active_correlators: Dict[str, "EventCorrelator"] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """
        Start the WMI event loop.  **This call blocks** — run it inside a
        daemon thread if you need the calling thread to remain free.

        Example::

            t = threading.Thread(target=monitor.start, daemon=True)
            t.start()
        """
        if not _WMI_AVAILABLE:
            logger.error(
                "wmi package is not installed.  "
                "Install it with:  pip install wmi pywin32"
            )
            return

        # WMI COM objects must be initialised per-thread on Windows.
        pythoncom.CoInitialize()
        try:
            logger.info("USBMonitor starting — listening for VolumeChangeEvents …")
            self._run_event_loop()
        finally:
            pythoncom.CoUninitialize()
            logger.info("USBMonitor stopped.")

    def stop(self) -> None:
        """Signal the event loop to exit gracefully."""
        self._stop_event.set()

    # ------------------------------------------------------------------
    # Internal — event loop
    # ------------------------------------------------------------------

    def _run_event_loop(self) -> None:
        c = wmi.WMI()

        # Win32_VolumeChangeEvent.EventType:
        #   1 = ConfigurationChanged, 2 = DeviceArrival,
        #   3 = DeviceRemoval, 4 = Docking
        watcher = c.Win32_VolumeChangeEvent.watch_for()

        while not self._stop_event.is_set():
            try:
                event = watcher(timeout_ms=self._poll_ms)
            except wmi.x_wmi_timed_out:
                # No event within the timeout window — loop again.
                continue
            except Exception as exc:  # noqa: BLE001
                logger.error("WMI watcher error: %s", exc, exc_info=True)
                break

            event_type: int = getattr(event, "EventType", 0)
            drive_name: str = getattr(event, "DriveName", "") or ""

            if event_type == 2:  # DeviceArrival
                self._handle_connect(c, drive_name)
            elif event_type == 3:  # DeviceRemoval
                self._handle_disconnect(drive_name)
            else:
                logger.debug(
                    "VolumeChangeEvent type=%s drive=%s (ignored)",
                    event_type,
                    drive_name,
                )

    # ------------------------------------------------------------------
    # Internal — connect / disconnect handlers
    # ------------------------------------------------------------------

    def _handle_connect(self, c: "wmi.WMI", drive_name: str) -> None:
        """Gather device metadata, persist a new devices row, and start FileWatcher."""
        session_id = str(uuid.uuid4())
        connected_at = _utcnow()
        # Normalise to "E:\" (with trailing backslash) for watchdog compatibility
        drive_letter = drive_name.rstrip("\\") + "\\"
        drive_letter_bare = drive_letter.rstrip("\\")

        logger.info(
            "USB device arrived: drive=%s  session=%s", drive_letter_bare, session_id
        )

        # Query hardware info
        disk_info = _query_disk_drive(c, drive_letter_bare)
        vol_info = _query_volume(c, drive_letter_bare)

        capacity = disk_info.get("capacity_bytes") or vol_info.get("capacity_bytes")

        # Compute device fingerprint
        sn = disk_info.get("serial_number")
        if sn is not None and sn.strip() not in ("", "—", "--"):
            fingerprint = f"SN:{sn.strip()}"
        else:
            vn = vol_info.get("volume_name") or "Unknown"
            fingerprint = f"VN:{vn}:CAP:{capacity or 0}"

        # Persist to database
        try:
            from db.database import insert_device
            insert_device(
                session_id=session_id,
                connected_at=connected_at,
                drive_letter=drive_letter_bare,
                volume_name=vol_info.get("volume_name"),
                serial_number=sn,
                vid=disk_info.get("vid"),
                pid=disk_info.get("pid"),
                manufacturer=disk_info.get("manufacturer"),
                capacity_bytes=capacity,
                device_fingerprint=fingerprint,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to insert device record: %s", exc, exc_info=True)

        # Track session
        with self._lock:
            self._active_sessions[drive_letter_bare] = session_id

        # ---- Phase 2: start FileWatcher ----------------------------------
        self._start_file_watcher(session_id, drive_letter)

        # Fire callback
        if self._on_connected:
            try:
                self._on_connected(session_id, drive_letter_bare)
            except Exception as exc:  # noqa: BLE001
                logger.error("on_device_connected callback raised: %s", exc, exc_info=True)

    def _handle_disconnect(self, drive_name: str) -> None:
        """Stop FileWatcher, mark the session as disconnected in the database."""
        drive_letter_bare = drive_name.rstrip("\\")

        with self._lock:
            session_id = self._active_sessions.pop(drive_letter_bare, None)

        if session_id is None:
            logger.warning(
                "DeviceRemoval for %s but no active session found — skipping.",
                drive_letter_bare,
            )
            return

        # ---- Phase 2: stop FileWatcher -----------------------------------
        self._stop_file_watcher(session_id)

        disconnected_at = _utcnow()
        logger.info(
            "USB device removed: drive=%s  session=%s  at=%s",
            drive_letter_bare,
            session_id,
            disconnected_at,
        )

        try:
            from db.database import update_device_disconnected
            update_device_disconnected(session_id=session_id, disconnected_at=disconnected_at)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to update disconnected_at: %s", exc, exc_info=True)

        if self._on_disconnected:
            try:
                self._on_disconnected(session_id)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "on_device_disconnected callback raised: %s", exc, exc_info=True
                )

    # ------------------------------------------------------------------
    # Internal — FileWatcher helpers
    # ------------------------------------------------------------------

    def _build_system_folders(self, usb_drive_letter: str) -> List[str]:
        """
        Watch ALL local drives (C:\, D:\, etc) except the active USB drive,
        AND specific user folders (Desktop, Documents, Downloads, OneDrive).
        """
        system_folders: List[str] = []
        
        # 1. User folders
        username: str = ""
        try:
            import win32api
            username = win32api.GetUserName()
        except Exception:  # noqa: BLE001
            username = os.environ.get("USERNAME") or os.environ.get("USER") or ""

        home = Path.home()
        for sub in ["Desktop", "Documents", "Downloads", "OneDrive"]:
            candidates = [
                Path("C:/Users") / username / sub,
                home / sub,
            ]
            for candidate in candidates:
                if candidate.is_dir():
                    system_folders.append(str(candidate))
                    break

        # 2. Local drives
        try:
            import win32api
            # GetLogicalDriveStrings returns a string like "C:\\\0D:\\\0"
            drives = [d for d in win32api.GetLogicalDriveStrings().split('\x00') if d]
            
            # Normalize the USB drive letter to "E:\" format to match win32api
            usb_norm = usb_drive_letter.upper()
            if not usb_norm.endswith("\\"):
                usb_norm += "\\"
                
            for drive in drives:
                if drive.upper() != usb_norm and drive not in system_folders:
                    system_folders.append(drive)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to get logical drives: %s", exc)

        return system_folders

    def _start_file_watcher(self, session_id: str, usb_path: str) -> None:
        """Instantiate and start an EventCorrelator and FileWatcher for this session."""
        try:
            from agent.file_watcher import FileWatcher
            from agent.event_correlator import EventCorrelator
            from agent.event_logger import write_file_event

            system_folders = self._build_system_folders(usb_path)
            
            # Start correlator — pass alert_engine if available
            correlator = EventCorrelator(
                db_write_callback=write_file_event,
                alert_engine=self._alert_engine,
            )
            correlator.start()
            
            watcher = FileWatcher(
                usb_path=usb_path,
                session_id=session_id,
                system_folders=system_folders,
                db_write_callback=correlator.receive_event,
            )
            watcher.start()

            with self._lock:
                self._active_watchers[session_id] = watcher
                self._active_correlators[session_id] = correlator

        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to start FileWatcher/Correlator: %s", exc, exc_info=True)

    def _stop_file_watcher(self, session_id: str) -> None:
        """Stop the FileWatcher and EventCorrelator associated with *session_id*."""
        with self._lock:
            watcher = self._active_watchers.pop(session_id, None)
            correlator = self._active_correlators.pop(session_id, None)

        if watcher is None:
            logger.debug("No FileWatcher registered for session %s", session_id)
            return

        try:
            watcher.stop()
        except Exception as exc:  # noqa: BLE001
            logger.error("Error stopping FileWatcher: %s", exc, exc_info=True)
            
        if correlator is not None:
            try:
                correlator.stop()
            except Exception as exc:  # noqa: BLE001
                logger.error("Error stopping EventCorrelator: %s", exc, exc_info=True)

    # ------------------------------------------------------------------
    # Convenience — snapshot of currently mounted sessions
    # ------------------------------------------------------------------

    def active_sessions(self) -> Dict[str, str]:
        """Return a copy of {drive_letter: session_id} for all live sessions."""
        with self._lock:
            return dict(self._active_sessions)
