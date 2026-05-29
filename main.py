"""
main.py
=======
Entry point for pendrive-tracker  —  Phase 1 + 2 + 3 + 4.

Run as Administrator (required for WMI + watchdog on Windows):
    python main.py

Full startup sequence:
  1. Set up rotating-file + stdout logging
  2. Initialise the SQLite database
  3. Start AlertEngine
  4. Start USBMonitor daemon thread
       → USB connect  → EventCorrelator + FileWatcher start
       → File events  → correlated → written to DB → alerts checked
       → USB remove   → FileWatcher + Correlator stop
  5. Start FastAPI dashboard in a daemon thread (uvicorn, port 8080)
  6. Open browser automatically
  7. Keep main alive until Ctrl+C
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import webbrowser
from pathlib import Path

# Ensure project root on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import settings
from db.database import init_db
from agent.usb_monitor import USBMonitor
from agent.alerting import AlertEngine


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _setup_logging() -> None:
    fmt     = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]

    if settings.LOG_FILE:
        log_path = Path(settings.LOG_FILE)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        from logging.handlers import RotatingFileHandler
        handlers.append(RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
        ))

    logging.basicConfig(
        level=getattr(logging, settings.LOG_LEVEL, logging.INFO),
        format=fmt, datefmt=datefmt, handlers=handlers,
    )


# ---------------------------------------------------------------------------
# USB callbacks (Phase 1)
# ---------------------------------------------------------------------------

def on_device_connected(session_id: str, drive_letter: str) -> None:
    logging.getLogger("main").info(
        "✅  USB CONNECTED   drive=%-5s  session=%s", drive_letter, session_id
    )

def on_device_disconnected(session_id: str) -> None:
    logging.getLogger("main").info(
        "🔌  USB DISCONNECTED  session=%s", session_id
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

_instance_socket = None

def main() -> None:
    print("PenDrive Tracker — Development Mode")
    print("For production use: python tray/tray_app.py")
    print("Tip: Run as Administrator for USB detection to work.\n")

    global _instance_socket
    _setup_logging()
    log = logging.getLogger("main")

    # Single-instance lock
    import socket
    try:
        _instance_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _instance_socket.bind(("127.0.0.1", 55912))
        _instance_socket.listen(1)
    except OSError:
        log.error("❌ Another instance of PenDrive Tracker is already running. Exiting.")
        sys.exit(1)

    log.info("=" * 64)
    log.info("  pendrive-tracker  —  Phase 1 + 2 + 3 + 4")
    log.info("=" * 64)
    log.info("  DB path      : %s", settings.DB_PATH)
    log.info("  Dashboard    : http://%s:%s", settings.DASHBOARD_HOST, settings.DASHBOARD_PORT)
    log.info("  System watch : %s", ", ".join(settings.WATCH_SYSTEM_FOLDERS))
    log.info("=" * 64)

    # 1 — Initialise database
    log.info("Initialising database …")
    init_db()
    log.info("Database ready.")

    # 2 — Alert Engine
    alert_engine = AlertEngine()
    alert_engine.start()

    # 3 — USB Monitor (auto-starts FileWatcher + EventCorrelator on connect)
    monitor = USBMonitor(
        on_device_connected=on_device_connected,
        on_device_disconnected=on_device_disconnected,
        alert_engine=alert_engine,
    )
    monitor_thread = threading.Thread(
        target=monitor.start, daemon=True, name="USBMonitorThread",
    )
    monitor_thread.start()
    log.info("USB monitor running — plug in a pen drive to start tracking.")
    log.info("File events: [TIME] ✦ OP | DIRECTION | filename | size\n")

    # 4 — Dashboard server
    try:
        from dashboard.server import start_dashboard_thread
        start_dashboard_thread(
            host=settings.DASHBOARD_HOST,
            port=settings.DASHBOARD_PORT,
        )
        time.sleep(1.5)  # Give uvicorn time to bind the port
        url = f"http://{settings.DASHBOARD_HOST}:{settings.DASHBOARD_PORT}"
        log.info("Dashboard live → %s", url)
        webbrowser.open(url)
    except Exception as exc:
        log.warning("Dashboard failed to start: %s", exc)

    # 5 — Keep alive
    try:
        while monitor_thread.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("\nShutdown requested …")
        monitor.stop()
        alert_engine.stop()
        monitor_thread.join(timeout=8)
        log.info("PenDrive Tracker stopped cleanly.")


if __name__ == "__main__":
    main()
