"""
dashboard/routes/events.py
==========================
Routes: /, /transfers, /alerts, /api/events/recent, /api/events/stats,
        /api/events/export, POST /alerts/{id}/acknowledge
"""
from __future__ import annotations

import csv
import io
from datetime import date
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from dashboard.templates_config import templates

router = APIRouter()


def _tpl(request: Request, name: str, ctx: dict):
    # Starlette 0.40+ API: request is the first positional argument.
    # Starlette automatically injects ctx["request"] via setdefault.
    return templates.TemplateResponse(request, name, ctx)


# ══ GET / ════════════════════════════════════════════════════════════════════
@router.get("/")
def dashboard_home(request: Request):
    from db.database import get_stats, get_active_device, list_file_events
    return _tpl(request, "index.html", {
        "active_page": "dashboard",
        "stats":  get_stats(),
        "device": get_active_device(),
        "events": list_file_events(limit=20),
    })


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
    return _tpl(request, "transfers.html", {
        "active_page": "transfers",
        "events": events, "total": total,
        "page": page, "per_page": per_page, "total_pages": total_pages,
        "filters": {
            "operation": operation or "", "direction": direction or "",
            "date_from": date_from or "", "date_to": date_to or "",
            "search":    search or "",
        },
    })


# ══ GET /alerts ══════════════════════════════════════════════════════════════
@router.get("/alerts")
def alerts_page(request: Request):
    from db.database import list_alerts
    from config.settings import settings
    return _tpl(request, "alerts.html", {
        "active_page":   "alerts",
        "alerts":        list_alerts(limit=200),
        "unacked_count": len(list_alerts(unacknowledged_only=True, limit=200)),
        "settings": {
            "MAX_TRANSFER_SIZE_MB": settings.MAX_TRANSFER_SIZE_MB,
            "SENSITIVE_EXTENSIONS": settings.SENSITIVE_EXTENSIONS,
        },
    })


# ══ POST /alerts/{id}/acknowledge ════════════════════════════════════════════
@router.post("/alerts/{alert_id}/acknowledge")
def ack_alert(alert_id: int):
    from db.database import acknowledge_alert
    acknowledge_alert(alert_id)
    return JSONResponse({"ok": True})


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
