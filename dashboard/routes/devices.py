"""
dashboard/routes/devices.py
===========================
Routes: /devices, /api/devices/active
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from dashboard.templates_config import templates

router = APIRouter()


# ══ GET /devices ═════════════════════════════════════════════════════════════
@router.get("/devices")
def devices_page(request: Request):
    from db.database import list_devices_with_counts, get_active_device
    active = get_active_device()
    return templates.TemplateResponse(request, "devices.html", {
        "active_page":       "devices",
        "devices":           list_devices_with_counts(limit=200),
        "active_fingerprint": active["device_fingerprint"] if active else None,
    })


# ══ GET /devices/{fingerprint}/sessions ══════════════════════════════════════
@router.get("/devices/{fingerprint}/sessions")
def device_sessions_page(request: Request, fingerprint: str):
    from db.database import list_device_sessions, get_active_device
    active = get_active_device()
    return templates.TemplateResponse(request, "device_sessions.html", {
        "active_page":       "devices",
        "sessions":          list_device_sessions(fingerprint, limit=200),
        "fingerprint":       fingerprint,
        "active_session_id": active["session_id"] if active else None,
    })


# ══ GET /api/devices/active ══════════════════════════════════════════════════
@router.get("/api/devices/active")
def api_active_device():
    from db.database import get_active_device
    return JSONResponse(get_active_device())


# ══ DELETE /api/devices/{fingerprint} ════════════════════════════════════════
@router.delete("/api/devices/{fingerprint}")
def api_delete_device(fingerprint: str):
    from db.database import delete_device_by_fingerprint
    success = delete_device_by_fingerprint(fingerprint)
    if success:
        return JSONResponse({"ok": True, "message": "Device and all its history deleted successfully."})
    return JSONResponse({"ok": False, "message": "Device not found or could not be deleted."}, status_code=404)
