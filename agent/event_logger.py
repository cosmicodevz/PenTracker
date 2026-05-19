"""
agent/event_logger.py
=====================
write_file_event(event_dict) — the single function EventCorrelator calls for
every correlated filesystem event.

Responsibilities:
  1. Compute entry_hash (tamper chain) via db.database.insert_file_event
  2. Insert the row into file_events
  3. Print a one-line human-readable summary to the terminal
  4. Return the new rowid so callers can attach it to alerts
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# ANSI colour codes — disabled automatically on non-TTY streams
_RESET  = "\033[0m"
_BOLD   = "\033[1m"
_CYAN   = "\033[96m"
_GREEN  = "\033[92m"
_YELLOW = "\033[93m"
_RED    = "\033[91m"
_GREY   = "\033[90m"
_MAGENTA = "\033[95m"

# Map operation → colour
_OP_COLOURS: Dict[str, str] = {
    "CREATE": _GREEN,
    "DELETE": _RED,
    "MODIFY": _YELLOW,
    "RENAME": _CYAN,
    "COPY":   _GREEN,
    "MOVE":   _MAGENTA,
}

def _colour_enabled() -> bool:
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()

def _fmt_size(size_bytes: Optional[int]) -> str:
    if size_bytes is None:
        return ""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 ** 3:
        return f"{size_bytes / 1024 ** 2:.1f} MB"
    return f"{size_bytes / 1024 ** 3:.2f} GB"

def _print_event(event: Dict[str, Any]) -> None:
    """
    Print a formatted one-liner to stdout.
    
    Examples:
    [HH:MM:SS] ✦ COPY  | SYSTEM → USB | report.pdf | 2.3 MB
    [HH:MM:SS] ✦ MOVE  | USB → SYSTEM | photo.jpg  | 840 KB
    [HH:MM:SS] ✦ DELETE| ON USB       | oldfile.txt|
    [HH:MM:SS] ✦ RENAME| ON USB       | a.txt → b.txt
    """
    use_colour = _colour_enabled()

    time_part = event.get("event_time", "")[11:19]  # Just HH:MM:SS
    op        = event.get("operation", "?").ljust(6)
    direction = event.get("direction", "")
    
    # Format direction string
    if direction == "SYSTEM_TO_USB":
        dir_str = "SYSTEM → USB".ljust(12)
    elif direction == "USB_TO_SYSTEM":
        dir_str = "USB → SYSTEM".ljust(12)
    elif direction == "ON_USB":
        dir_str = "ON USB".ljust(12)
    else:
        dir_str = direction.ljust(12)
        
    fname = event.get("file_name") or "?"
    if op.strip() == "RENAME":
        # For rename, display oldname -> newname
        src_name = os.path.basename(event.get("src_path", ""))
        dst_name = os.path.basename(event.get("dst_path", "")) if event.get("dst_path") else fname
        fname_str = f"{src_name} → {dst_name}"
    else:
        fname_str = fname

    size_str  = _fmt_size(event.get("file_size_bytes")) if op.strip() not in ("DELETE", "RENAME") else ""
    
    # Format size conditionally
    size_part = f" | {size_str}" if size_str else "|"

    if use_colour:
        colour = _OP_COLOURS.get(event.get("operation", ""), "")
        line = (
            f"{_GREY}[{time_part}]{_RESET} ✦ "
            f"{colour}{_BOLD}{op}{_RESET}| "
            f"{_CYAN}{dir_str}{_RESET} | "
            f"{fname_str.ljust(20)}{size_part}"
        )
    else:
        line = f"[{time_part}] ✦ {op}| {dir_str} | {fname_str.ljust(20)}{size_part}"

    print(line, flush=True)

def write_file_event(event: Dict[str, Any]) -> Optional[int]:
    """
    Persist *event* to the file_events table and print it to the terminal.

    Parameters
    ----------
    event:
        Dictionary produced by ``EventCorrelator``.
        Required keys: session_id, event_type, direction, src_path, operation.

    Returns
    -------
    int | None
        The new file_events rowid, or None if the insert failed.
    """
    try:
        _print_event(event)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Terminal print failed: %s", exc)

    try:
        from db.database import insert_file_event
        rowid = insert_file_event(
            session_id=event["session_id"],
            event_type=event["event_type"],
            direction=event["direction"],
            src_path=event.get("src_path", ""),
            event_time=event.get("event_time"),
            operation=event.get("operation"),
            dst_path=event.get("dst_path"),
            file_name=event.get("file_name"),
            file_size_bytes=event.get("file_size_bytes"),
            file_hash=event.get("file_hash"),
            username=event.get("username"),
            process_name=None,
        )
        return rowid
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Failed to persist file_event (type=%s path=%s): %s",
            event.get("event_type"),
            event.get("src_path"),
            exc,
            exc_info=True,
        )
        return None
