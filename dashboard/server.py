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

import asyncio
import json
import queue
from typing import List
from contextlib import asynccontextmanager

# Thread-safe queue — the DB writer thread puts events here
# This works from ANY thread with no asyncio complications
_sse_event_queue = queue.SimpleQueue()

# List of asyncio queues, one per connected browser tab
_sse_clients: List[asyncio.Queue] = []

def sse_broadcast_from_thread(event_dict: dict):
    """
    Called from DB writer thread (non-async context).
    Simply puts event on the thread-safe queue.
    No asyncio, no event loop — cannot fail silently.
    """
    try:
        message = json.dumps(event_dict, default=str)
        _sse_event_queue.put_nowait(message)
    except Exception as e:
        print(f"[SSE] broadcast_from_thread error: {e}")

async def _sse_dispatcher():
    """
    Runs as an asyncio background task inside FastAPI's event loop.
    Polls the thread-safe queue and pushes messages to all 
    connected SSE clients.
    This runs INSIDE the asyncio event loop — no threading issues.
    """
    print("[SSE] Dispatcher started.")
    while True:
        # Non-blocking check of the thread-safe queue
        try:
            message = _sse_event_queue.get_nowait()
            # Push to all connected clients
            dead = []
            for client_queue in _sse_clients:
                try:
                    client_queue.put_nowait(message)
                except asyncio.QueueFull:
                    dead.append(client_queue)
            for d in dead:
                if d in _sse_clients:
                    _sse_clients.remove(d)
        except queue.Empty:
            pass
        
        # Yield control back to event loop briefly
        await asyncio.sleep(0.05)  # 50ms — 20 checks per second

@asynccontextmanager
async def lifespan(app):
    # Start SSE dispatcher as background asyncio task
    task = asyncio.create_task(_sse_dispatcher())
    print("[SSE] Dispatcher task created.")
    yield
    task.cancel()

app = FastAPI(title="PenDrive Tracker", docs_url=None, redoc_url=None, lifespan=lifespan)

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
