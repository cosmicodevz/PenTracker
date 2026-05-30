import ctypes
import logging
import os
import sys
import time
import threading
from datetime import datetime
import webbrowser
import socket

import pystray
from PIL import Image, ImageDraw

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config.settings import settings
from db.database import init_db

logger = logging.getLogger("tray_app")

DB_PATH = settings.DB_PATH

# ---------------------------------------------------------------------------
# PIL Image generation for dynamic System Tray icons (Part 1A)
# ---------------------------------------------------------------------------
def make_icon(active: bool) -> Image.Image:
    """
    Generate the system tray icon dynamically using Pillow.
    - 64x64 RGBA canvas (transparent background)
    - Dark rounded rectangle base (#0a0c12)
    - White simple USB plug outline (connector bar + body rectangle + 2 prongs)
    - Status indicator dot in bottom-right corner (14px):
        active=True  → Green (#2ed573)
        active=False → Red (#ff4757)
    """
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded rectangle base
    draw.rounded_rectangle([0, 0, 63, 63], radius=12, fill="#0a0c12")

    # Draw simple USB plug shape in white lines
    # Connector bar at top
    draw.rectangle([25, 10, 39, 20], outline="white", width=2)
    # Body rectangle
    draw.rectangle([20, 20, 44, 44], outline="white", width=2)
    # Two prongs at bottom
    draw.line([27, 44, 27, 54], fill="white", width=2)
    draw.line([37, 44, 37, 54], fill="white", width=2)

    # Status circle in bottom-right corner (14px diameter)
    color = "#2ed573" if active else "#ff4757"
    draw.ellipse([46, 46, 60, 60], fill=color)

    return img


# ---------------------------------------------------------------------------
# TrayApp application container class (Part 1B)
# ---------------------------------------------------------------------------
class TrayApp:
    def __init__(self) -> None:
        self.monitor = None           # USBMonitor instance
        self.alert_engine = None      # AlertEngine instance
        self.dashboard = None         # dashboard server thread or process
        self._uvicorn_server = None   # uvicorn.Server instance — used for clean shutdown
        self._service_mode = False    # True when tray is connected to a Windows Service
        self.is_monitoring = True
        self.icon = None              # pystray.Icon instance
        self.start_time = datetime.now()

    def build_menu(self) -> pystray.Menu:
        """Construct the system tray context menu."""
        return pystray.Menu(
            pystray.MenuItem("PenDrive Tracker", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: "● Monitoring Active" if self.is_monitoring else "○ Monitoring Paused",
                None, enabled=False
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Dashboard", self.open_dashboard, default=True),
            pystray.MenuItem("Open Logs Folder", self.open_logs_folder),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: "Pause Monitoring" if self.is_monitoring else "Resume Monitoring",
                self.toggle_monitoring
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self.exit_app)
        )

    def open_dashboard(self, icon=None, item=None) -> None:
        """Launch the web browser pointing to the local dashboard."""
        url = f"http://localhost:{settings.DASHBOARD_PORT}"
        logger.info("Opening dashboard in browser: %s", url)
        webbrowser.open(url)

    def open_logs_folder(self, icon=None, item=None) -> None:
        """Open Windows File Explorer focused on the logs/DB directory."""
        db_folder = os.path.dirname(os.path.abspath(DB_PATH))
        logger.info("Opening logs/DB directory in explorer: %s", db_folder)
        os.makedirs(db_folder, exist_ok=True)
        import subprocess
        subprocess.Popen(f'explorer "{db_folder}"')

    def toggle_monitoring(self, icon=None, item=None) -> None:
        """Toggle monitoring state, update active status dot, and send notification toast."""
        self.is_monitoring = not self.is_monitoring
        if self.is_monitoring:
            if self.monitor:
                self.monitor.resume()
            if self.icon:
                self.icon.icon = make_icon(active=True)
            self.show_toast(
                "Monitoring Resumed", 
                "PenDrive Tracker is now monitoring USB activity."
            )
        else:
            if self.monitor:
                self.monitor.pause()
            if self.icon:
                self.icon.icon = make_icon(active=False)
            self.show_toast(
                "Monitoring Paused",
                "USB activity tracking has been paused."
            )
        if self.icon:
            self.icon.update_menu()

    def show_toast(self, title: str, message: str) -> None:
        """Display a Windows native desktop toast notification."""
        if not getattr(settings, "WINDOWS_NOTIFICATIONS_ENABLED", True):
            return
        try:
            from plyer import notification
            notification.notify(
                title=title,
                message=message,
                app_name="PenDrive Tracker",
                timeout=4
            )
        except Exception as exc:
            logger.warning("Failed to display notification toast: %s", exc)

    def start_monitoring(self) -> None:
        """Initialize database, and start AlertEngine, USBMonitor, and Dashboard server."""
        logger.info("Initializing Database...")
        init_db()

        logger.info("Starting AlertEngine...")
        from agent.alerting import AlertEngine
        self.alert_engine = AlertEngine()
        self.alert_engine.start()

        logger.info("Starting USBMonitor thread...")
        from agent.usb_monitor import USBMonitor
        self.monitor = USBMonitor(
            on_device_connected=self._on_device_connected,
            on_device_disconnected=self._on_device_disconnected,
            alert_engine=self.alert_engine,
            toast_callback=self.show_toast,
        )
        self.monitor_thread = threading.Thread(
            target=self.monitor.start, daemon=True, name="USBMonitorThread"
        )
        self.monitor_thread.start()

        logger.info("Starting Dashboard FastAPI server...")
        self.start_dashboard_server()

    def start_dashboard_server(self) -> None:
        """Launch uvicorn runner inside a daemon thread, keeping a server
        reference so we can signal a clean shutdown on exit."""
        import uvicorn
        from dashboard.server import app as fastapi_app

        config = uvicorn.Config(
            fastapi_app,
            host=settings.DASHBOARD_HOST,
            port=settings.DASHBOARD_PORT,
            log_level="error",
        )
        server = uvicorn.Server(config)
        self._uvicorn_server = server  # keep reference for clean shutdown

        def run_uvicorn():
            import asyncio
            asyncio.run(server.serve())

        self.dashboard_thread = threading.Thread(
            target=run_uvicorn, daemon=True, name="DashboardUvicornThread"
        )
        self.dashboard_thread.start()

    def _on_device_connected(self, session_id: str, drive_letter: str) -> None:
        logger.info("Device connected dynamically: drive=%s, session=%s", drive_letter, session_id)

    def _on_device_disconnected(self, session_id: str) -> None:
        logger.info("Device disconnected dynamically: session=%s", session_id)

    def _start_service_watchdog(self) -> None:
        """Start a background thread that monitors the Windows Service port.
        If the service disappears (port goes dead), auto-exit the tray app.
        Only used when tray is in service-connected mode (_service_mode=True).
        """
        def _watch():
            port = int(settings.DASHBOARD_PORT)
            check_interval = 5   # seconds between probes
            consecutive_failures = 0
            failure_threshold = 2  # how many consecutive failures before exit

            # Give the service a moment to fully start before we start watching
            time.sleep(8)

            while True:
                try:
                    probe = socket.socket()
                    probe.settimeout(2.0)
                    result = probe.connect_ex(("127.0.0.1", port))
                    probe.close()
                except Exception:
                    result = -1

                if result != 0:
                    consecutive_failures += 1
                    logger.warning(
                        "Service watchdog: port %s unreachable (failure %d/%d)",
                        port, consecutive_failures, failure_threshold
                    )
                    if consecutive_failures >= failure_threshold:
                        logger.info(
                            "Service appears to have stopped. Exiting tray app."
                        )
                        self.show_toast(
                            "PenDrive Tracker",
                            "The monitoring service has stopped. Tray icon closing."
                        )
                        time.sleep(2)  # let toast show
                        self.exit_app()
                        return
                else:
                    consecutive_failures = 0  # reset on success

                time.sleep(check_interval)

        watchdog_thread = threading.Thread(
            target=_watch, daemon=True, name="ServiceWatchdogThread"
        )
        watchdog_thread.start()
        logger.info("Service watchdog thread started (polling port %s every 5s).", settings.DASHBOARD_PORT)

    def run(self) -> None:
        """
        Execute app startup:
        - Prevents conflicts by checking if port 8080 is in use (Correction 3)
        - Elevates privileges only if running standalone and not as Admin (Correction 4)
        - Triggers notifications and initializes the Tray Icon loop.
        """
        # 1. First probe if the background Windows Service is already running (port 8080 active)
        s = socket.socket()
        s.settimeout(1.0)
        result = s.connect_ex(("127.0.0.1", int(settings.DASHBOARD_PORT)))
        s.close()
        
        service_active = (result == 0)

        # 2. Only request Administrator elevation if the background service is NOT running
        # (Meaning we need to spin up the local watchdog & WMI tracking engine here)
        if not service_active and not ctypes.windll.shell32.IsUserAnAdmin():
            logger.info("Not running as Admin and service is inactive. Elevating privileges...")
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, 
                " ".join(sys.argv), None, 1
            )
            sys.exit(0)

        # Setup standard logging configuration
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )

        if service_active:
            logger.info("Port %s is already occupied. Connecting to the running Windows Service.", settings.DASHBOARD_PORT)
            # Tray acts as a lightweight front-end for the Windows Service
            self._service_mode = True
            time.sleep(1.5)
            self.open_dashboard()
            self.show_toast(
                "PenDrive Tracker", 
                "Connected to running service."
            )
            # Watch the service: if it stops/is removed, auto-exit this tray
            self._start_service_watchdog()
        else:
            logger.info("Port %s is free. Starting monitoring engines locally.", settings.DASHBOARD_PORT)
            self._service_mode = False
            self.start_monitoring()
            time.sleep(1.5)
            self.open_dashboard()
            self.show_toast(
                "PenDrive Tracker Started",
                "Monitoring active. Click tray icon to open dashboard."
            )

        # Initialize and launch the Pystray Tray Icon
        self.icon = pystray.Icon(
            name="PenDriveTracker",
            icon=make_icon(active=True),
            title="PenDrive Tracker",
            menu=self.build_menu()
        )
        self.icon.run()

    def exit_app(self, icon=None, item=None) -> None:
        """Gracefully stop active monitors and terminate the process."""
        logger.info("Exiting PenDrive Tracker application...")

        # --- 1. Signal uvicorn to stop (only when running engines locally, not in service mode) ---
        if not self._service_mode and self._uvicorn_server is not None:
            try:
                self._uvicorn_server.should_exit = True
                logger.info("Signalled uvicorn server to exit.")
            except Exception as exc:
                logger.warning("Could not signal uvicorn shutdown: %s", exc)

        # --- 2. Stop tray icon ---
        if self.icon:
            self.icon.stop()

        # --- 3. Stop local monitoring engines (only in standalone mode) ---
        if not self._service_mode:
            if self.monitor:
                try:
                    self.monitor.stop()
                except Exception:
                    pass
            if self.alert_engine:
                try:
                    self.alert_engine.stop()
                except Exception:
                    pass

        # --- 4. Brief wait so uvicorn can close its socket, then hard-exit ---
        time.sleep(0.5)
        logger.info("PenDrive Tracker stopped.")
        os._exit(0)


if __name__ == "__main__":
    if '--install-service' in sys.argv:
        from service.service_manager import install
        install()
        sys.exit(0)
    elif '--remove-service' in sys.argv:
        from service.service_manager import remove
        remove()
        sys.exit(0)
    else:
        app = TrayApp()
        app.run()
