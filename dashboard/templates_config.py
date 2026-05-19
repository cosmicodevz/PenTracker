"""
dashboard/templates_config.py
=============================
Single shared Jinja2Templates instance imported by all route modules.
Using markupsafe.Markup for HTML-returning filters avoids the need to
disable autoescape (which breaks Jinja2's LRU cache key in newer versions).
"""
from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates
from markupsafe import Markup

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


# ── Custom filters ───────────────────────────────────────────────────────────

def _fmt_bytes(n):
    if n is None: return "—"
    if n < 1024: return f"{n} B"
    if n < 1024**2: return f"{n/1024:.1f} KB"
    if n < 1024**3: return f"{n/1024**2:.1f} MB"
    return f"{n/1024**3:.2f} GB"


def _op_badge(op: str | None) -> Markup:
    css = {"COPY": "copy", "MOVE": "move", "DELETE": "delete",
           "RENAME": "rename", "CREATE": "create", "MODIFY": "modify"
           }.get((op or "").upper(), "modify")
    return Markup(f'<span class="badge badge-{css}">{op or "—"}</span>')


def _dir_badge(d: str | None) -> Markup:
    label_map = {
        "SYSTEM_TO_USB": ("sys-usb",  "SYS → USB"),
        "USB_TO_SYSTEM": ("usb-sys",  "USB → SYS"),
        "ON_USB":        ("on-usb",   "On USB"),
    }
    css, label = label_map.get(d or "", ("on-usb", d or "—"))
    return Markup(f'<span class="badge badge-{css}">{label}</span>')


def _op_row_class(op: str | None) -> str:
    return {"COPY": "op-copy", "MOVE": "op-move", "DELETE": "op-delete",
            "RENAME": "op-rename", "CREATE": "op-create", "MODIFY": "op-modify"
            }.get((op or "").upper(), "")


templates.env.filters["fmt_bytes"]    = _fmt_bytes
templates.env.filters["op_badge"]     = _op_badge
templates.env.filters["dir_badge"]    = _dir_badge
templates.env.filters["op_row_class"] = _op_row_class
