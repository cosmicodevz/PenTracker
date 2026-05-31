"""
dashboard/routes/events.py
==========================
Routes: /, /transfers, /alerts, /settings, and all rules configuration,
data purges, and API endpoints.
"""
from __future__ import annotations

import csv
import io
import shutil
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from dashboard.templates_config import templates

router = APIRouter()


# ── Helper for Env Persistence ───────────────────────────────────────────────

def _save_env_var(key: str, value: str):
    """Write settings keys directly into the project .env root file."""
    from config.settings import _PROJECT_ROOT
    env_path = _PROJECT_ROOT / ".env"
    lines = []
    if env_path.exists():
        try:
            lines = env_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            pass
    
    found = False
    new_line = f"{key}={value}"
    for i, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[i] = new_line
            found = True
            break
    if not found:
        lines.append(new_line)
        
    try:
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as e:
        print(f"Error persisting setting {key}: {e}")


def _get_common_ctx(request: Request, page_title: str, active_page: str) -> dict:
    """Consolidated template context processor with live disk space analysis."""
    from db.database import get_active_device, list_alerts
    from config.settings import settings
    
    active_device = get_active_device()
    if active_device and active_device.get("drive_letter"):
        try:
            # Query the dynamic storage specifications
            usage = shutil.disk_usage(active_device["drive_letter"] + "\\")
            active_device["used_bytes"] = usage.used
            active_device["free_bytes"] = usage.free
            active_device["capacity_bytes"] = usage.total
            active_device["used_percent"] = int((usage.used / usage.total) * 100)
        except Exception:
            pass

    unread_alerts = len(list_alerts(unacknowledged_only=True, limit=500))
    
    return {
        "request": request,
        "page_title": page_title,
        "active_page": active_page,
        "active_device": active_device,
        "unread_alerts": unread_alerts,
        "tracking_enabled": settings.TRACKING_ENABLED,
    }


def _tpl(request: Request, name: str, ctx: dict):
    return templates.TemplateResponse(request, name, ctx)


# ══ GET / ════════════════════════════════════════════════════════════════════
@router.get("/")
def dashboard_home(request: Request):
    from db.database import get_stats, list_file_events
    ctx = _get_common_ctx(request, "Dashboard", "dashboard")
    ctx.update({
        "stats":  get_stats(),
        "events": list_file_events(limit=20),
    })
    return _tpl(request, "index.html", ctx)


# ══ GET /transfers ════════════════════════════════════════════════════════════
@router.get("/transfers")
def transfers(
    request: Request,
    operation:  Optional[str] = None,
    direction:  Optional[str] = None,
    date_from:  Optional[str] = None,
    date_to:    Optional[str] = None,
    search:     Optional[str] = None,
    session_id: Optional[str] = None,
    page: int = 1,
    per_page: int = 25,
):
    from db.database import get_events_filtered, count_events_filtered
    offset = (page - 1) * per_page
    events = get_events_filtered(
        operation=operation, direction=direction,
        date_from=date_from, date_to=date_to,
        search=search, session_id=session_id,
        limit=per_page, offset=offset,
    )
    total = count_events_filtered(
        operation=operation, direction=direction,
        date_from=date_from, date_to=date_to,
        search=search, session_id=session_id,
    )
    total_pages = max(1, (total + per_page - 1) // per_page)
    
    ctx = _get_common_ctx(request, "File Transfers", "transfers")
    ctx.update({
        "events": events, "total": total,
        "page": page, "per_page": per_page, "total_pages": total_pages,
        "filters": {
            "operation": operation or "", "direction": direction or "",
            "date_from": date_from or "", "date_to": date_to or "",
            "search":    search or "",
        },
    })
    return _tpl(request, "transfers.html", ctx)


# ══ GET /alerts ══════════════════════════════════════════════════════════════
@router.get("/alerts")
def alerts_page(request: Request):
    from db.database import list_alerts
    from config.settings import settings
    ctx = _get_common_ctx(request, "SOC Alerts Manager", "alerts")
    ctx.update({
        "alerts": list_alerts(limit=500),
        "settings": {
            "MAX_TRANSFER_SIZE_MB": settings.MAX_TRANSFER_SIZE_MB,
            "SENSITIVE_EXTENSIONS": settings.SENSITIVE_EXTENSIONS,
        },
    })
    return _tpl(request, "alerts.html", ctx)


# ══ GET /settings ════════════════════════════════════════════════════════════
@router.get("/settings")
def settings_page(request: Request):
    from config.settings import settings
    ctx = _get_common_ctx(request, "Settings Configuration", "settings")
    ctx.update({
        "settings": {
            "WATCH_SYSTEM_FOLDERS": settings.WATCH_SYSTEM_FOLDERS,
            "ALERT_EMAIL": settings.ALERT_EMAIL,
            "SMTP_HOST": settings.SMTP_HOST,
            "SMTP_PORT": settings.SMTP_PORT,
            "SMTP_USER": settings.SMTP_USER,
            "SMTP_PASSWORD": settings.SMTP_PASSWORD,
            "TRACKING_ENABLED": settings.TRACKING_ENABLED,
            "WINDOWS_NOTIFICATIONS_ENABLED": settings.WINDOWS_NOTIFICATIONS_ENABLED,
        },
    })
    return _tpl(request, "settings.html", ctx)


# ══ POST /alerts/{id}/acknowledge ════════════════════════════════════════════
@router.post("/api/alerts/{alert_id}/acknowledge")
def ack_alert(alert_id: int):
    from db.database import acknowledge_alert
    acknowledge_alert(alert_id)
    return JSONResponse({"ok": True})


# ══ POST /api/alerts/acknowledge-all ═════════════════════════════════════════
@router.post("/api/alerts/acknowledge-all")
def acknowledge_all():
    from db.database import get_engine
    from sqlalchemy import text
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("UPDATE alerts SET acknowledged = 1"))
    return JSONResponse({"ok": True})


# ══ POST /api/settings/alerts ════════════════════════════════════════════════

class AlertsConfigPayload(BaseModel):
    max_transfer_size_mb: float
    sensitive_extensions: list[str]


@router.post("/api/settings/alerts")
def save_alerts_config(payload: AlertsConfigPayload):
    from config.settings import settings
    
    # Update active singleton configurations
    settings.MAX_TRANSFER_SIZE_MB = payload.max_transfer_size_mb
    settings.SENSITIVE_EXTENSIONS = payload.sensitive_extensions
    
    # Persist to physical .env variable storage
    _save_env_var("MAX_TRANSFER_SIZE_MB", str(payload.max_transfer_size_mb))
    _save_env_var("SENSITIVE_EXTENSIONS", ",".join(payload.sensitive_extensions))
    
    return JSONResponse({"ok": True})


# ══ POST /api/settings/monitoring ════════════════════════════════════════════

class MonitoringConfigPayload(BaseModel):
    watch_system_folders: list[str]
    correlation_window: int
    delay_tolerance: int


@router.post("/api/settings/monitoring")
def save_monitoring_config(payload: MonitoringConfigPayload):
    from config.settings import settings
    
    # Update active singleton configurations
    settings.WATCH_SYSTEM_FOLDERS = payload.watch_system_folders
    
    # Persist to physical .env variable storage
    _save_env_var("WATCH_SYSTEM_FOLDERS", ",".join(payload.watch_system_folders))
    _save_env_var("CORRELATION_WINDOW", str(payload.correlation_window))
    _save_env_var("DELAY_TOLERANCE", str(payload.delay_tolerance))
    
    return JSONResponse({"ok": True})


# ══ POST /api/settings/notifications ═════════════════════════════════════════

class NotificationsConfigPayload(BaseModel):
    alert_email: Optional[str] = None
    smtp_host: str
    smtp_port: int
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None


@router.post("/api/settings/notifications")
def save_notifications_config(payload: NotificationsConfigPayload):
    from config.settings import settings
    
    # Update active singleton configurations
    settings.ALERT_EMAIL = payload.alert_email
    settings.SMTP_HOST = payload.smtp_host
    settings.SMTP_PORT = payload.smtp_port
    settings.SMTP_USER = payload.smtp_user
    settings.SMTP_PASSWORD = payload.smtp_password
    
    # Persist to physical .env variable storage
    _save_env_var("ALERT_EMAIL", payload.alert_email or "")
    _save_env_var("SMTP_HOST", payload.smtp_host)
    _save_env_var("SMTP_PORT", str(payload.smtp_port))
    _save_env_var("SMTP_USER", payload.smtp_user or "")
    _save_env_var("SMTP_PASSWORD", payload.smtp_password or "")
    
    return JSONResponse({"ok": True})


# ══ POST /api/settings/notifications-toggle ══════════════════════════════════

class NotificationsTogglePayload(BaseModel):
    notifications_enabled: bool


@router.post("/api/settings/notifications-toggle")
def save_notifications_toggle(payload: NotificationsTogglePayload):
    from config.settings import settings
    
    settings.WINDOWS_NOTIFICATIONS_ENABLED = payload.notifications_enabled
    _save_env_var("WINDOWS_NOTIFICATIONS_ENABLED", str(payload.notifications_enabled).lower())
    
    return JSONResponse({"ok": True})


# ══ POST /api/settings/tracking ═══════════════════════════════════════════════

class TrackingConfigPayload(BaseModel):
    tracking_enabled: bool


@router.post("/api/settings/tracking")
def save_tracking_config(payload: TrackingConfigPayload):
    from config.settings import settings
    from agent.usb_monitor import USBMonitor
    
    settings.TRACKING_ENABLED = payload.tracking_enabled
    _save_env_var("TRACKING_ENABLED", str(payload.tracking_enabled).lower())
    
    if USBMonitor._instance:
        if not payload.tracking_enabled:
            USBMonitor._instance.disable_all_tracking()
        else:
            import threading
            
            def sync_wrapper():
                import pythoncom
                pythoncom.CoInitialize()
                try:
                    USBMonitor._instance._sync_and_recover_on_startup()
                finally:
                    pythoncom.CoUninitialize()
                    
            threading.Thread(
                target=sync_wrapper,
                daemon=True,
                name="USBMonitorDynamicSync"
            ).start()
            
    return JSONResponse({"ok": True})


# ══ POST /api/data/clear-old ═════════════════════════════════════════════════
@router.post("/api/data/clear-old")
def clear_old_data():
    from db.database import get_engine
    from sqlalchemy import text
    
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    engine = get_engine()
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM file_events WHERE event_time < :cutoff"),
            {"cutoff": cutoff}
        )
        rowcount = result.rowcount
    return JSONResponse({"ok": True, "message": f"Wiped {rowcount} archived event logs older than 30 days successfully."})


# ══ POST /api/data/clear-all ════════════════════════════════════════=========
@router.post("/api/data/clear-all")
def clear_all_data():
    from db.database import get_engine
    from sqlalchemy import text
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM file_events"))
        conn.execute(text("DELETE FROM devices"))
        conn.execute(text("DELETE FROM alerts"))
    return JSONResponse({"ok": True, "message": "All connected device history, sessions, and file event records have been completely wiped."})


# ══ GET /api/events/stream ════════════════════════════════════════════════════
@router.get("/api/events/stream")
async def event_stream(request: Request):
    from dashboard.server import _sse_clients
    import asyncio
    
    client_queue = asyncio.Queue(maxsize=200)
    _sse_clients.append(client_queue)
    print(f"[SSE] Client connected. Total: {len(_sse_clients)}")
    
    async def generate():
        try:
            # Send connected confirmation immediately
            yield "data: {\"type\": \"connected\"}\n\n"
            
            while True:
                if await request.is_disconnected():
                    print("[SSE] Client disconnected.")
                    break
                try:
                    message = await asyncio.wait_for(
                        client_queue.get(), 
                        timeout=20.0
                    )
                    yield f"data: {message}\n\n"
                except asyncio.TimeoutError:
                    # Keepalive ping
                    yield "data: {\"type\": \"ping\"}\n\n"
        finally:
            if client_queue in _sse_clients:
                _sse_clients.remove(client_queue)
            print(f"[SSE] Client removed. Remaining: {len(_sse_clients)}")
    
    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Content-Type": "text/event-stream",
        }
    )


# ══ GET /api/events/recent ════════════════════════════════════════════════════
@router.get("/api/events/recent")
def api_recent():
    from db.database import list_file_events
    return JSONResponse(list_file_events(limit=50))


# ══ GET /api/events/stats ════════════════════════════════════════════════════
@router.get("/api/events/stats")
def api_stats():
    from db.database import get_stats
    return JSONResponse(get_stats())


# ══ GET /api/events/export ════════════════════════════════════════════════════
@router.get("/api/events/export")
def api_export():
    from db.database import get_all_events_for_export
    rows = get_all_events_for_export()
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "event_time", "operation", "direction", "file_name",
        "file_size_bytes", "src_path", "dst_path", "username",
    ])
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    fname = f"pendrive_log_{date.today().isoformat()}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ══ DELETE /api/events/{event_id} ════════════════════════════════════════════
@router.delete("/api/events/{event_id}")
def api_delete_event(event_id: int):
    from db.database import delete_file_event
    success = delete_file_event(event_id)
    if success:
        return JSONResponse({"ok": True, "message": "Event deleted successfully."})
    return JSONResponse({"ok": False, "message": "Event not found or could not be deleted."}, status_code=404)


# ══ POST /api/utils/open-folder ══════════════════════════════════════════════
class OpenFolderPayload(BaseModel):
    path: str


@router.post("/api/utils/open-folder")
def open_folder(payload: OpenFolderPayload):
    import subprocess
    from pathlib import Path
    
    path_str = payload.path.strip()
    if not path_str:
        return JSONResponse({"ok": False, "message": "Path is empty."}, status_code=400)
    
    path = Path(path_str)
    try:
        if path.exists():
            if path.is_file():
                subprocess.Popen(f'explorer.exe /select,"{path}"')
            else:
                subprocess.Popen(f'explorer.exe "{path}"')
            return JSONResponse({"ok": True})
        else:
            parent = path.parent
            if parent.exists():
                subprocess.Popen(f'explorer.exe "{parent}"')
                return JSONResponse({"ok": True, "message": f"File does not exist. Opened parent directory."})
            else:
                return JSONResponse({"ok": False, "message": "Drive or folder not available. Make sure the USB is plugged in."}, status_code=404)
    except Exception as e:
        return JSONResponse({"ok": False, "message": f"Failed to open folder: {e}"}, status_code=500)

