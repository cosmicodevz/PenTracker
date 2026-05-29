"""
dashboard/server.py
===================
FastAPI application factory + uvicorn launcher for the web dashboard.

Usage (called from main.py):
    from dashboard.server import start_dashboard_thread
    start_dashboard_thread(host="127.0.0.1", port=8080)
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

from config.settings import RESOURCE_PATH
import os

STATIC_DIR    = os.path.join(RESOURCE_PATH, "dashboard", "static")

app = FastAPI(title="PenDrive Tracker", docs_url=None, redoc_url=None)

# Mount static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Include routers
from dashboard.routes.events  import router as events_router   # noqa: E402
from dashboard.routes.devices import router as devices_router  # noqa: E402

app.include_router(events_router)
app.include_router(devices_router)


def start_dashboard_thread(host: str = "127.0.0.1", port: int = 8080) -> threading.Thread:
    """Start uvicorn in a daemon thread and return it."""
    import uvicorn

    config = uvicorn.Config(
        app=app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    thread = threading.Thread(
        target=server.run,
        daemon=True,
        name="DashboardThread",
    )
    thread.start()
    logger.info("Dashboard server started → http://%s:%s", host, port)
    return thread
