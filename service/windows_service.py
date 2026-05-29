import sys
import os
import threading
import time
import logging

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import win32serviceutil
import win32service
import win32event
import servicemanager

from config.settings import settings
from db.database import init_db
from agent.usb_monitor import USBMonitor
from agent.alerting import AlertEngine

logger = logging.getLogger("service")

class PenDriveTrackerService(win32serviceutil.ServiceFramework):
    _svc_name_         = "PenDriveTrackerSvc"
    _svc_display_name_ = "PenDrive Tracker Service"
    _svc_description_  = "Monitors USB pen drive activity and file operations."

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.monitor = None
        self.alert_engine = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        servicemanager.LogMsg(
            servicemanager.EVENTLOG_INFORMATION_TYPE,
            servicemanager.PYS_SERVICE_STARTED,
            (self._svc_name_, "")
        )
        self.main()

    def main(self):
        # Change current working directory to project root so that all relative database, 
        # log, and system watchers resolve cleanly relative to the workspace (not C:\Windows\System32)
        os.chdir(PROJECT_ROOT)

        # Initialize file logging for service environment
        log_dir = os.path.join(PROJECT_ROOT, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_file = os.path.join(log_dir, "pendrive_tracker.log")
        
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            handlers=[
                logging.FileHandler(log_file, encoding="utf-8")
            ]
        )

        logger.info("Service starting up...")
        
        try:
            # 1. Initialize database
            logger.info("Initializing database from service...")
            init_db()

            # 2. Start Alert Engine
            logger.info("Starting Alert Engine from service...")
            self.alert_engine = AlertEngine()
            self.alert_engine.start()

            # 3. Start WMI USB Monitor thread
            logger.info("Starting USBMonitor thread from service...")
            self.monitor = USBMonitor(
                alert_engine=self.alert_engine,
            )
            self.monitor_thread = threading.Thread(
                target=self.monitor.start, daemon=True, name="ServiceUSBMonitorThread"
            )
            self.monitor_thread.start()

            # 4. Start Dashboard FastAPI server in daemon thread
            logger.info("Starting Dashboard server on port %s from service...", settings.DASHBOARD_PORT)
            def run_uvicorn():
                import uvicorn
                from dashboard.server import app as fastapi_app
                # Prevent standard output write errors in windows service context
                sys.stdout = open(os.devnull, 'w')
                sys.stderr = open(os.devnull, 'w')
                uvicorn.run(
                    fastapi_app, 
                    host=settings.DASHBOARD_HOST, 
                    port=settings.DASHBOARD_PORT, 
                    log_level="error"
                )

            self.dashboard_thread = threading.Thread(
                target=run_uvicorn, daemon=True, name="ServiceDashboardUvicornThread"
            )
            self.dashboard_thread.start()

            logger.info("Service fully initialized. Awaiting stop event.")

            # 5. Keep alive until stop event
            win32event.WaitForSingleObject(self.stop_event, win32event.INFINITE)

            logger.info("Service stop requested. Cleaning up monitoring engines...")
            
            # 6. Stop everything cleanly
            if self.monitor:
                self.monitor.stop()
            if self.alert_engine:
                self.alert_engine.stop()

            logger.info("Service stopped cleanly.")

        except Exception as exc:
            logger.error("Error in service runtime loop: %s", exc, exc_info=True)
            servicemanager.LogErrorMsg(f"PenDriveTrackerService error: {exc}")


if __name__ == "__main__":
    win32serviceutil.HandleCommandLine(PenDriveTrackerService)
