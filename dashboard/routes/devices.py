"""
dashboard/routes/devices.py
===========================
Routes: /devices, /devices/{fingerprint}/sessions, /api/devices/active,
        and device catalog purging.
"""
from __future__ import annotations

import shutil
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from dashboard.templates_config import templates

router = APIRouter()


# ── Helper for Page Context ──────────────────────────────────────────────────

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


# ══ GET /devices ═════════════════════════════════════════════════════════════
@router.get("/devices")
def devices_page(request: Request):
    from db.database import list_devices_with_counts, get_active_fingerprints
    active_fingerprints = get_active_fingerprints()
    ctx = _get_common_ctx(request, "Device Management", "devices")
    ctx.update({
        "devices":             list_devices_with_counts(limit=200),
        "active_fingerprints": active_fingerprints,
    })
    return templates.TemplateResponse(request, "devices.html", ctx)


# ══ GET /devices/{fingerprint}/sessions ══════════════════════════════════════
@router.get("/devices/{fingerprint}/sessions")
def device_sessions_page(request: Request, fingerprint: str):
    from db.database import list_device_sessions, get_active_device
    active = get_active_device()
    ctx = _get_common_ctx(request, "Device Sessions", "devices")
    ctx.update({
        "sessions":          list_device_sessions(fingerprint, limit=200),
        "fingerprint":       fingerprint,
        "active_session_id": active["session_id"] if active else None,
    })
    return templates.TemplateResponse(request, "device_sessions.html", ctx)


# ══ GET /api/devices/active ══════════════════════════════════════════════════
@router.get("/api/devices/active")
def api_active_device():
    from db.database import get_active_device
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
    return JSONResponse(active_device)


# ══ DELETE /api/devices/{fingerprint} ════════════════════════════════════════
@router.delete("/api/devices/{fingerprint}")
def api_delete_device(fingerprint: str):
    from db.database import delete_device_by_fingerprint
    success = delete_device_by_fingerprint(fingerprint)
    if success:
        return JSONResponse({"ok": True, "message": "Device and all session logs deleted successfully from catalog."})
    return JSONResponse({"ok": False, "message": "Device not found or could not be purged."}, status_code=404)
