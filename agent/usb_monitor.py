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

        # ---- logical → partition (optimized WQL associators query) -------
        partition_id: Optional[str] = None
        try:
            query = f"ASSOCIATORS OF {{Win32_LogicalDisk.DeviceID='{letter}'}} WHERE AssocClass=Win32_LogicalDiskToPartition"
            partitions = c.query(query)
            if partitions:
                partition_id = str(getattr(partitions[0], "DeviceID", "") or getattr(partitions[0], "Name", "") or "")
        except Exception as assoc_exc:
            logger.debug("Optimized WQL associators query failed: %s. Falling back to full scan.", assoc_exc)
            
        if not partition_id:
            try:
                # Fallback to full scan in case ASSOCIATORS query has permissions/namespace issues
                assocs = c.Win32_LogicalDiskToPartition()
                for assoc in assocs:
                    dep_obj = assoc.Dependent
                    if dep_obj:
                        device_id = getattr(dep_obj, "DeviceID", "") or getattr(dep_obj, "Name", "") or ""
                        device_id_str = str(device_id)
                        if letter in device_id_str:
                            ant_obj = assoc.Antecedent
                            if ant_obj:
                                partition_id = str(getattr(ant_obj, "DeviceID", "") or getattr(ant_obj, "Name", "") or "")
                            break
            except Exception as scan_exc:
                logger.error("Failed to fallback query logical disk partition: %s", scan_exc)

        if not partition_id:
            logger.debug("No partition association for %s", letter)
            return info

        # Extract e.g. 'Disk #1, Partition #0' → disk_index = 1
        disk_index_match = re.search(r"Disk #(\d+)", partition_id)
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
    Extract VID / PID from the parent USB device ID by executing a high-performance
    direct query on Win32_PnPEntity, falling back to a full association scan if needed.
    """
    if not pnp_device_id:
        return None, None
    try:
        pnp_id_str = str(pnp_device_id)
        pnp_id_part = pnp_id_str.split("\\")[-1]
        serial_part = pnp_id_part.split("&")[0]
        
        # 1. Fast direct query based on instance/serial number (takes ~10-20ms)
        devices = c.query(
            f"SELECT DeviceID, PNPDeviceID FROM Win32_PnPEntity "
            f"WHERE DeviceID LIKE '%{serial_part}%' AND DeviceID LIKE 'USB\\\\%'"
        )
        for dev in devices:
            device_id_str = str(getattr(dev, "DeviceID", "") or getattr(dev, "PNPDeviceID", "") or "")
            if "VID_" in device_id_str and "PID_" in device_id_str:
                vid_m = re.search(r"VID_([0-9A-Fa-f]{4})", device_id_str)
                pid_m = re.search(r"PID_([0-9A-Fa-f]{4})", device_id_str)
                if vid_m and pid_m:
                    return vid_m.group(1).upper(), pid_m.group(1).upper()
        
        # 2. Clean fallback to the original full controller devices scan if direct query yielded no match
        for assoc in c.Win32_USBControllerDevice():
            dependent_obj = assoc.Dependent
            if not dependent_obj:
                continue
                
            device_id = getattr(dependent_obj, "DeviceID", "") or getattr(dependent_obj, "PNPDeviceID", "") or ""
            device_id_str = str(device_id)
            
            # Dependent looks like: USB\VID_0951&PID_1666\...
            if pnp_id_part in device_id_str:
                vid_m = re.search(r"VID_([0-9A-Fa-f]{4})", device_id_str)
                pid_m = re.search(r"PID_([0-9A-Fa-f]{4})", device_id_str) # Fixed: correctly search for PID_ (was VID_)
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
    _instance: Optional[USBMonitor] = None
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
        toast_callback: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        USBMonitor._instance = self
        self._on_connected = on_device_connected
        self._on_disconnected = on_device_disconnected
        self._poll_ms = poll_interval_ms
        self._alert_engine = alert_engine
        self._stop_event = threading.Event()
        self._toast_callback = toast_callback
        self._is_paused = False  # Track paused state for Correction 2

        # Map drive_letter → session_id so we can match disconnect events
        self._active_sessions: Dict[str, str] = {}
        # Map session_id → FileWatcher so we can stop it on disconnect
        self._active_watchers: Dict[str, "FileWatcher"] = {}
        # Map session_id → EventCorrelator so we can stop it on disconnect
        self._active_correlators: Dict[str, "EventCorrelator"] = {}
        self._lock = threading.Lock()

    def pause(self) -> None:
        """Pause monitoring: watchdog events will be dropped immediately (Correction 2)."""
        self._is_paused = True
        logger.info("USBMonitor paused — events will be dropped.")

    def resume(self) -> None:
        """Resume monitoring: watchdog events will be passed to correlator (Correction 2)."""
        self._is_paused = False
        logger.info("USBMonitor resumed — events will be correlated.")

    def disable_all_tracking(self) -> None:
        """Dynamically stop all active watchers, correlators, and mark sessions disconnected."""
        logger.info("Disabling all active tracking sessions globally.")
        with self._lock:
            # 1. Stop all active file watchers
            for session_id, watcher in list(self._active_watchers.items()):
                try:
                    watcher.stop()
                except Exception as e:
                    logger.error("Error stopping watcher for session %s: %s", session_id, e)
            self._active_watchers.clear()

            # 2. Stop all active correlators
            for session_id, correlator in list(self._active_correlators.items()):
                try:
                    correlator.stop()
                except Exception as e:
                    logger.error("Error stopping correlator for session %s: %s", session_id, e)
            self._active_correlators.clear()

            # 3. Mark active sessions as disconnected in the database
            try:
                from db.database import get_active_sessions, update_device_disconnected
                active_db_sessions = get_active_sessions()
                for session in active_db_sessions:
                    update_device_disconnected(session_id=session["session_id"], disconnected_at=_utcnow())
            except Exception as e:
                logger.error("Error marking active db sessions as disconnected: %s", e)

            # 4. Clear active sessions mapping
            self._active_sessions.clear()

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
            logger.info("USBMonitor starting — listening for VolumeChangeEvents & WPD Devices …")
            
            # Intelligent startup synchronization to verify actual connected devices
            try:
                self._sync_and_recover_on_startup()
            except Exception as startup_exc:
                logger.error("Error during startup USB/MTP state synchronization: %s", startup_exc, exc_info=True)
            
            # Start WPD/MTP monitor thread
            self._wpd_thread = threading.Thread(
                target=self._run_wpd_event_loop, daemon=True, name="WPDMonitorThread"
            )
            self._wpd_thread.start()
            
            self._run_event_loop()
        finally:
            pythoncom.CoUninitialize()
            logger.info("USBMonitor stopped.")

    def _run_wpd_event_loop(self) -> None:
        """Daemon thread loop for WPD/MTP mobile device connection events using lightweight device change notifications."""
        pythoncom.CoInitialize()
        try:
            c = wmi.WMI()
            
            # Watch for any hardware device change event
            watcher = c.Win32_DeviceChangeEvent.watch_for()
            
            # Perform initial sync at event loop start
            self._sync_wpd_devices(c)
            
            while not self._stop_event.is_set():
                try:
                    event = watcher(timeout_ms=1000)
                    event_type = getattr(event, "EventType", 0)
                    
                    # EventType 2 = Device Arrival, 3 = Device Removal
                    if event_type in (2, 3):
                        logger.info("Hardware change event caught (EventType=%d). Re-scanning WPD devices...", event_type)
                        self._sync_wpd_devices(c)
                except wmi.x_wmi_timed_out:
                    pass
                except Exception as exc:
                    logger.error("Error in WPD device watcher loop: %s. Recreating watcher...", exc, exc_info=True)
                    time.sleep(2.0)
                    try:
                        watcher = c.Win32_DeviceChangeEvent.watch_for()
                    except Exception as re_exc:
                        logger.error("Failed to recreate WPD device change watcher: %s", re_exc)
        finally:
            pythoncom.CoUninitialize()

    def _sync_wpd_devices(self, c: "wmi.WMI") -> None:
        """Synchronize currently connected dynamic WPD devices with the active sessions."""
        try:
            # 1. Fetch currently connected WPD devices from the system
            current_physical_devices = {}
            for dev in c.Win32_PnPEntity(PNPClass="WPD"):
                pnp_id = str(getattr(dev, "PNPDeviceID", ""))

                # IMPORTANT: Windows also exposes regular USB mass-storage drives
                # under the WPD layer via the "SWD\WPDBUSENUM" namespace.
                # These are NOT mobile phones — they are ordinary flash drives that
                # are already tracked by the Vol​ume​Change​Event loop.
                # Skip them here so they are never treated as MTP devices.
                if pnp_id.upper().startswith("SWD\\WPDBUSENUM"):
                    logger.debug(
                        "Skipping WPDBUSENUM entry (USB mass-storage, not MTP): %s", pnp_id
                    )
                    continue

                caption = str(getattr(dev, "Caption", "Unknown Mobile Device"))
                manufacturer = str(getattr(dev, "Manufacturer", "—"))
                sn = pnp_id.split("\\")[-1] if pnp_id else "Unknown"
                fingerprint = f"MTP:{sn}"
                
                vid_m = re.search(r"VID_([0-9A-Fa-f]{4})", pnp_id)
                pid_m = re.search(r"PID_([0-9A-Fa-f]{4})", pnp_id)
                vid = vid_m.group(1).upper() if vid_m else None
                pid = pid_m.group(1).upper() if pid_m else None
                
                current_physical_devices[fingerprint] = {
                    "ti": dev,
                    "caption": caption,
                    "manufacturer": manufacturer,
                    "serial_number": sn,
                    "vid": vid,
                    "pid": pid,
                    "fingerprint": fingerprint
                }
                
            # 2. Find any active sessions that have been unplugged
            active_keys = []
            with self._lock:
                active_keys = list(self._active_sessions.keys())
                
            for key in active_keys:
                if key.startswith("MTP:"):
                    # key looks like "MTP:MTP:xxxx", fingerprint is "MTP:xxxx"
                    fingerprint = key[4:]
                    if fingerprint not in current_physical_devices:
                        logger.info("Mobile phone %s disconnected dynamically.", fingerprint)
                        self._handle_wpd_disconnect_by_fingerprint(fingerprint)
                        
            # 3. Find any new devices that need to be connected
            for fingerprint, pd in current_physical_devices.items():
                session_key = f"MTP:{fingerprint}"
                with self._lock:
                    is_active = session_key in self._active_sessions
                    
                if not is_active:
                    logger.info("Mobile phone %s arrived dynamically.", pd["caption"])
                    self._handle_wpd_connect_data(pd)
                    
        except Exception as exc:
            logger.error("Error during dynamic WPD synchronization: %s", exc, exc_info=True)

    def _handle_wpd_connect_data(self, pd: dict) -> None:
        """Handle connection of a mobile phone with pre-resolved details."""
        from config.settings import settings
        if not settings.TRACKING_ENABLED:
            logger.info("Tracking is disabled globally. Ignoring WPD arrival event.")
            return

        caption = pd["caption"]
        sn = pd["serial_number"]
        manufacturer = pd["manufacturer"]
        vid = pd["vid"]
        pid = pd["pid"]
        fingerprint = pd["fingerprint"]
        
        # Check if already active
        with self._lock:
            if f"MTP:{fingerprint}" in self._active_sessions:
                return
                
        session_id = str(uuid.uuid4())
        connected_at = _utcnow()
        
        logger.info(
            "Mobile Device (MTP) connected: name=%s  serial=%s  session=%s",
            caption, sn, session_id
        )
        
        try:
            from db.database import insert_device
            insert_device(
                session_id=session_id,
                connected_at=connected_at,
                drive_letter="MTP",
                volume_name=caption,
                serial_number=sn,
                vid=vid,
                pid=pid,
                manufacturer=manufacturer,
                capacity_bytes=None,
                device_fingerprint=fingerprint,
            )
        except Exception as exc:
            logger.error("Failed to insert MTP device record: %s", exc, exc_info=True)
            
        with self._lock:
            self._active_sessions[f"MTP:{fingerprint}"] = session_id

        # Trigger toast notification for MTP (Correction 1 / spec 1C)
        if getattr(self, "_toast_callback", None):
            try:
                self._toast_callback(
                    "USB Device Connected",
                    f"{caption} on MTP\\ — Tracking started"
                )
            except Exception as toast_exc:
                logger.error("Failed to trigger MTP connect toast: %s", toast_exc)
            
        if self._on_connected:
            try:
                self._on_connected(session_id, f"MTP ({caption})")
            except Exception as exc:
                logger.error("on_device_connected callback raised for MTP: %s", exc, exc_info=True)

    def _handle_wpd_disconnect_by_fingerprint(self, fingerprint: str) -> None:
        """Handle disconnection of a mobile phone by fingerprint."""
        with self._lock:
            session_id = self._active_sessions.pop(f"MTP:{fingerprint}", None)
            
        if session_id is None:
            return
            
        caption = "Unknown Mobile Device"
        try:
            from db.database import get_device
            dev_row = get_device(session_id)
            if dev_row:
                caption = dev_row.get("volume_name", "Unknown Mobile Device")
        except Exception:
            pass
            
        disconnected_at = _utcnow()
        logger.info(
            "Mobile Device (MTP) removed: name=%s  fingerprint=%s  session=%s  at=%s",
            caption, fingerprint, session_id, disconnected_at
        )

        # Count file events for toast notification (Correction 1 / spec 1C)
        file_count = 0
        try:
            from db.database import get_engine
            from sqlalchemy import text
            engine = get_engine()
            with engine.connect() as conn:
                file_count = conn.execute(
                    text("SELECT COUNT(*) FROM file_events WHERE session_id = :sid"),
                    {"sid": session_id}
                ).scalar() or 0
        except Exception as db_exc:
            logger.debug("Failed to query events for WPD disconnect toast: %s", db_exc)
        
        try:
            from db.database import update_device_disconnected
            update_device_disconnected(session_id=session_id, disconnected_at=disconnected_at)
        except Exception as exc:
            logger.error("Failed to update disconnected_at for MTP: %s", exc, exc_info=True)

        if getattr(self, "_toast_callback", None):
            try:
                self._toast_callback(
                    "USB Device Removed",
                    f"{caption} removed — {file_count} operations recorded"
                )
            except Exception as toast_exc:
                logger.error("Failed to trigger WPD disconnect toast: %s", toast_exc)
            
        if self._on_disconnected:
            try:
                self._on_disconnected(session_id)
            except Exception as exc:
                logger.error("on_device_disconnected callback raised for MTP: %s", exc, exc_info=True)

    def _is_physical_usb_drive(self, c: "wmi.WMI", drive_letter_bare: str) -> bool:
        """Verify if a drive is a real physical USB storage device (removable or external USB hard disk)."""
        try:
            logical_disks = c.Win32_LogicalDisk(DeviceID=drive_letter_bare)
            if logical_disks:
                drive_type = logical_disks[0].DriveType
                if drive_type == 2:  # DRIVE_REMOVABLE (e.g. Standard USB flash drive)
                    return True
                
                if drive_type == 3:  # DRIVE_FIXED (e.g. External USB HDD/SSD or Google Drive virtual mount)
                    disk_info = _query_disk_drive(c, drive_letter_bare)
                    interface_type = disk_info.get("interface_type")
                    if interface_type and "USB" in str(interface_type).upper():
                        return True
        except Exception as exc:
            logger.warning("Error checking if %s is a physical USB drive: %s", drive_letter_bare, exc)
        return False

    def _sync_and_recover_on_startup(self) -> None:
        """
        Scan for physically connected USB removable drives and MTP mobile devices at startup,
        match them with active sessions in the database, mark stale sessions as disconnected,
        and automatically resume monitoring for any physically present devices.
        """
        from config.settings import settings
        if not settings.TRACKING_ENABLED:
            logger.info("Tracking is disabled globally. Marking all active sessions in database as disconnected.")
            try:
                from db.database import get_active_sessions, update_device_disconnected
                active_db_sessions = get_active_sessions()
                for session in active_db_sessions:
                    update_device_disconnected(session_id=session["session_id"], disconnected_at=_utcnow())
            except Exception as e:
                logger.error("Error marking active db sessions as disconnected on startup: %s", e)
            return

        c = wmi.WMI()
        
        # 1. Fetch all physically connected removable drives (DriveType=2 or external USB disks)
        physical_drives = []
        try:
            for drive in c.Win32_LogicalDisk():
                drive_letter_bare = drive.DeviceID.rstrip("\\")
                
                # Check if it's a real physical USB drive
                if not self._is_physical_usb_drive(c, drive_letter_bare):
                    continue
                
                # Query hardware info
                disk_info = _query_disk_drive(c, drive_letter_bare)
                vol_info = _query_volume(c, drive_letter_bare)
                capacity = disk_info.get("capacity_bytes") or vol_info.get("capacity_bytes")
                
                # Compute fingerprint
                sn = disk_info.get("serial_number")
                if sn is not None and sn.strip() not in ("", "—", "--"):
                    fingerprint = f"SN:{sn.strip()}"
                else:
                    vn = vol_info.get("volume_name") or "Unknown"
                    fingerprint = f"VN:{vn}:CAP:{capacity or 0}"
                
                physical_drives.append({
                    "drive_letter_bare": drive_letter_bare,
                    "volume_name": vol_info.get("volume_name"),
                    "serial_number": sn,
                    "capacity_bytes": capacity,
                    "device_fingerprint": fingerprint,
                    "vid": disk_info.get("vid"),
                    "pid": disk_info.get("pid"),
                    "manufacturer": disk_info.get("manufacturer"),
                    "disk_info": disk_info,
                    "vol_info": vol_info,
                    "is_mtp": False
                })
        except Exception as exc:
            logger.error("Failed to query physical drives via WMI at startup: %s", exc)
            
        # 1.5 Fetch all physically connected WPD/MTP devices
        # NOTE: Skip SWD\WPDBUSENUM entries — those are just regular USB
        # mass-storage drives seen through the WPD layer, already handled above.
        try:
            for dev in c.Win32_PnPEntity(PNPClass="WPD"):
                pnp_id = str(getattr(dev, "PNPDeviceID", ""))

                if pnp_id.upper().startswith("SWD\\WPDBUSENUM"):
                    logger.debug(
                        "Startup: skipping WPDBUSENUM entry (USB mass-storage, not MTP): %s", pnp_id
                    )
                    continue

                caption = str(getattr(dev, "Caption", "Unknown Mobile Device"))
                manufacturer = str(getattr(dev, "Manufacturer", "—"))
                sn = pnp_id.split("\\")[-1] if pnp_id else "Unknown"
                fingerprint = f"MTP:{sn}"
                
                vid_m = re.search(r"VID_([0-9A-Fa-f]{4})", pnp_id)
                pid_m = re.search(r"PID_([0-9A-Fa-f]{4})", pnp_id)
                vid = vid_m.group(1).upper() if vid_m else None
                pid = pid_m.group(1).upper() if pid_m else None
                
                physical_drives.append({
                    "drive_letter_bare": "MTP",
                    "volume_name": caption,
                    "serial_number": sn,
                    "capacity_bytes": None,
                    "device_fingerprint": fingerprint,
                    "vid": vid,
                    "pid": pid,
                    "manufacturer": manufacturer,
                    "is_mtp": True,
                    "ti": dev
                })
        except Exception as exc:
            logger.error("Failed to query WPD devices at startup: %s", exc)
            
        logger.info("Found %d physically connected USB/MTP device(s) on startup.", len(physical_drives))
        for pd in physical_drives:
            logger.info("  -> Device detected: %s (fingerprint: %s, MTP=%s)", pd["volume_name"] or pd["drive_letter_bare"], pd["device_fingerprint"], pd["is_mtp"])
            
        # 2. Get active sessions from the database
        from db.database import get_active_sessions, update_device_disconnected
        active_db_sessions = []
        try:
            active_db_sessions = get_active_sessions()
        except Exception as exc:
            logger.error("Failed to retrieve active sessions from database: %s", exc)
            
        # 3. Match physical drives with database active sessions
        adopted_session_ids = set()
        adopted_drive_letters = set()
        
        for session in active_db_sessions:
            session_id = session["session_id"]
            db_drive_letter = session["drive_letter"]
            db_fingerprint = session["device_fingerprint"]
            
            # Look for a matching physical drive
            matching_drive = None
            for pd in physical_drives:
                is_mtp = pd.get("is_mtp")
                if is_mtp:
                    if db_drive_letter == "MTP" and pd["device_fingerprint"] == db_fingerprint:
                        matching_drive = pd
                        break
                else:
                    if pd["drive_letter_bare"].upper() == db_drive_letter.upper() and pd["device_fingerprint"] == db_fingerprint:
                        matching_drive = pd
                        break
            
            if matching_drive:
                logger.info(
                    "Adopting active USB/MTP session: drive=%s, session=%s, fingerprint=%s",
                    db_drive_letter, session_id, db_fingerprint
                )
                with self._lock:
                    if matching_drive.get("is_mtp"):
                        self._active_sessions[f"MTP:{db_fingerprint}"] = session_id
                    else:
                        self._active_sessions[db_drive_letter] = session_id
                
                if not matching_drive.get("is_mtp"):
                    # Start file watcher and event correlator
                    # Note: self._start_file_watcher expects normalized drive letter with trailing slash (e.g. "E:\\")
                    usb_path_normalized = db_drive_letter.rstrip("\\") + "\\"
                    self._start_file_watcher(session_id, usb_path_normalized)
                
                adopted_session_ids.add(session_id)
                adopted_drive_letters.add(f"MTP:{db_fingerprint}".upper() if matching_drive.get("is_mtp") else db_drive_letter.upper())
                
                # Also fire callback to keep main/UI updated
                if self._on_connected:
                    try:
                        self._on_connected(session_id, f"MTP ({matching_drive['volume_name']})" if matching_drive.get("is_mtp") else db_drive_letter)
                    except Exception as cb_exc:
                        logger.error("on_device_connected callback raised on adoption: %s", cb_exc)
            else:
                # Mark stale session as disconnected in the database
                logger.info(
                    "Marking stale USB/MTP session as disconnected: drive=%s, session=%s",
                    db_drive_letter, session_id
                )
                try:
                    # Use current time as disconnection timestamp since it was disconnected before service start
                    update_device_disconnected(session_id=session_id, disconnected_at=_utcnow())
                except Exception as update_exc:
                    logger.error("Failed to mark stale session %s as disconnected: %s", session_id, update_exc)
                    
        # 4. For any physical drives that were NOT adopted, register them as new connections
        for pd in physical_drives:
            check_key = f"MTP:{pd['device_fingerprint']}".upper() if pd.get("is_mtp") else pd["drive_letter_bare"].upper()
            if check_key not in adopted_drive_letters:
                logger.info(
                    "Detected new/untracked physical drive at startup: %s (MTP=%s). Registering...",
                    pd["volume_name"] or pd["drive_letter_bare"], pd.get("is_mtp")
                )
                try:
                    if pd.get("is_mtp"):
                        self._handle_wpd_connect_data(pd)
                    else:
                        # Trigger the normal connection handler
                        self._handle_connect(c, pd["drive_letter_bare"])
                except Exception as conn_exc:
                    logger.error("Failed to connect drive %s at startup: %s", pd["drive_letter_bare"], conn_exc)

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
                logger.error("WMI watcher error: %s. Recreating watcher...", exc, exc_info=True)
                time.sleep(2.0)
                try:
                    watcher = c.Win32_VolumeChangeEvent.watch_for()
                except Exception as re_exc:
                    logger.error("Failed to recreate VolumeChange watcher: %s", re_exc)
                continue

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
        from config.settings import settings
        if not settings.TRACKING_ENABLED:
            logger.info("Tracking is disabled globally. Ignoring arrival event.")
            return

        drive_letter_bare = drive_name.rstrip("\\")
        
        # Filter out non-physical USB drives (e.g. Google Drive virtual mounts, internal SSDs)
        if not self._is_physical_usb_drive(c, drive_letter_bare):
            logger.debug("Drive %s is not a physical USB drive — ignoring connection event.", drive_letter_bare)
            return

        session_id = str(uuid.uuid4())
        connected_at = _utcnow()
        # Normalise to "E:\" (with trailing backslash) for watchdog compatibility
        drive_letter = drive_letter_bare + "\\"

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

        # Trigger toast notification (Correction 1 / spec 1C)
        if getattr(self, "_toast_callback", None):
            try:
                volume_name = vol_info.get("volume_name") or "USB Drive"
                self._toast_callback(
                    "USB Device Connected",
                    f"{volume_name} on {drive_letter_bare}\\ — Tracking started"
                )
            except Exception as toast_exc:
                logger.error("Failed to trigger connect toast: %s", toast_exc)

        # Broadcast SSE event for live UI update
        try:
            from dashboard.server import sse_broadcast_from_thread
            sse_broadcast_from_thread({
                "type": "device_connected",
                "session_id": session_id,
                "drive_letter": drive_letter_bare
            })
        except Exception as e:
            logger.debug("Failed to send SSE device_connected: %s", e)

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

        # Get volume name and count file events for toast notification (Correction 1 / spec 1C)
        volume_name = "USB Drive"
        file_count = 0
        try:
            from db.database import get_device, get_engine
            from sqlalchemy import text
            dev = get_device(session_id)
            if dev:
                volume_name = dev.get("volume_name") or "USB Drive"
            
            engine = get_engine()
            with engine.connect() as conn:
                file_count = conn.execute(
                    text("SELECT COUNT(*) FROM file_events WHERE session_id = :sid"),
                    {"sid": session_id}
                ).scalar() or 0
        except Exception as db_exc:
            logger.debug("Failed to query details for disconnect toast: %s", db_exc)

        try:
            from db.database import update_device_disconnected
            update_device_disconnected(session_id=session_id, disconnected_at=disconnected_at)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to update disconnected_at: %s", exc, exc_info=True)

        if getattr(self, "_toast_callback", None):
            try:
                self._toast_callback(
                    "USB Device Removed",
                    f"{volume_name} removed — {file_count} operations recorded"
                )
            except Exception as toast_exc:
                logger.error("Failed to trigger disconnect toast: %s", toast_exc)

        # Broadcast SSE event for live UI update
        try:
            from dashboard.server import sse_broadcast_from_thread
            sse_broadcast_from_thread({
                "type": "device_disconnected",
                "session_id": session_id,
                "drive_letter": drive_letter_bare
            })
        except Exception as e:
            logger.debug("Failed to send SSE device_disconnected: %s", e)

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
            from dashboard.server import sse_broadcast_from_thread
            correlator = EventCorrelator(
                db_write_callback=write_file_event,
                alert_engine=self._alert_engine,
                system_folders=system_folders,
                sse_callback=sse_broadcast_from_thread,
            )
            correlator.start()
            
            # Wrapper callback to check pause state before correlating (Correction 2)
            def wrapped_callback(event_data):
                from config.settings import settings
                if getattr(self, "_is_paused", False) or not getattr(settings, "TRACKING_ENABLED", True):
                    logger.debug("Monitoring is paused or tracking is disabled — dropping file event: %s", event_data)
                    return
                correlator.receive_event(event_data)

            watcher = FileWatcher(
                usb_path=usb_path,
                session_id=session_id,
                system_folders=system_folders,
                db_write_callback=wrapped_callback,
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
