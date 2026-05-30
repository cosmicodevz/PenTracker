"""
db/database.py
==============
SQLite connection layer using SQLAlchemy (core / text-only, no ORM models).
Provides:
  - get_engine()        — returns a cached Engine bound to DB_PATH
  - init_db()           — runs schema.sql to create tables if absent
  - CRUD helpers for devices, file_events, and alerts
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import create_engine, text, Engine

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Internal module-level engine cache
# ---------------------------------------------------------------------------
_engine: Optional[Engine] = None
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _utcnow() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------------------
# Engine / initialisation
# ---------------------------------------------------------------------------

def get_engine(db_path: str | None = None) -> Engine:
    """
    Return (and cache) a SQLAlchemy Engine.

    Parameters
    ----------
    db_path:
        Absolute or relative path to the SQLite file.
        Falls back to the DB_PATH from config/settings if not provided.
    """
    global _engine
    if _engine is not None:
        return _engine

    if db_path is None:
        # Lazy import to avoid circular dependency
        from config.settings import settings
        db_path = settings.DB_PATH

    db_path = str(db_path)
    # Ensure parent directory exists
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    connect_url = f"sqlite:///{db_path}"
    _engine = create_engine(
        connect_url,
        connect_args={"check_same_thread": False},
        echo=False,
    )
    logger.info("SQLAlchemy engine created → %s", connect_url)
    return _engine


def init_db(db_path: str | None = None) -> None:
    """
    Execute schema.sql against the database, creating tables that do not
    already exist.  Safe to call on every startup (uses IF NOT EXISTS).
    """
    engine = get_engine(db_path)
    sql_text = SCHEMA_PATH.read_text(encoding="utf-8")

    with engine.begin() as conn:
        # SQLite supports multiple statements only via executescript-style;
        # split on ";" and execute each non-empty statement individually.
        for statement in sql_text.split(";"):
            statement = statement.strip()
            if statement:
                conn.execute(text(statement))

        # Migration: Add device_fingerprint if it doesn't exist
        try:
            conn.execute(text("ALTER TABLE devices ADD COLUMN device_fingerprint TEXT"))
            logger.info("Migrated schema: added device_fingerprint to devices")
        except Exception:
            # Column likely already exists
            pass

    logger.info("Database initialised from schema.sql")


# ---------------------------------------------------------------------------
# Helper — tamper-chain hash
# ---------------------------------------------------------------------------

def _compute_entry_hash(row: Dict[str, Any], prev_hash: Optional[str]) -> str:
    """
    Compute a SHA-256 digest over (prev_hash + serialised row fields).
    This creates an append-only tamper-evident chain for file_events.
    """
    payload = json.dumps(
        {**row, "prev_hash": prev_hash or ""},
        sort_keys=True,
        default=str,
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def _last_entry_hash(conn, session_id: str) -> Optional[str]:
    """Return the entry_hash of the most-recent file_events row for a session."""
    row = conn.execute(
        text(
            "SELECT entry_hash FROM file_events "
            "WHERE session_id = :sid "
            "ORDER BY id DESC LIMIT 1"
        ),
        {"sid": session_id},
    ).fetchone()
    return row[0] if row else None


# ===========================================================================
# DEVICES CRUD
# ===========================================================================

def get_or_create_device_session(device_info: dict, db_path: str | None = None) -> str:
    """
    Try to find an existing device by fingerprint.
    Fingerprint priority:
      1. serial_number if not None and not empty
      2. volume_name + capacity_bytes as fallback
    
    Always INSERT a new row in devices table for each new connection 
    session (we still want connection history), BUT also add a 
    'device_fingerprint' column to link sessions of the same physical device.
    
    Returns: session_id (UUID string) for this connection session
    """
    import uuid as _uuid

    session_id = str(_uuid.uuid4())
    connected_at = _utcnow()
    connected_at_dt = datetime.now(timezone.utc)

    sn = device_info.get("serial_number")
    vn = device_info.get("volume_name") or "Unknown"
    cap = device_info.get("capacity_bytes")

    if sn is not None and sn.strip() not in ("", "—", "--"):
        fingerprint = f"SN:{sn.strip()}"
    else:
        fingerprint = f"VN:{vn}:CAP:{cap or 0}"

    insert_device(
        session_id=session_id,
        connected_at=connected_at,
        drive_letter=device_info.get("drive_letter"),
        volume_name=vn,
        serial_number=sn,
        vid=device_info.get("vid"),
        pid=device_info.get("pid"),
        manufacturer=device_info.get("manufacturer"),
        capacity_bytes=cap,
        device_fingerprint=fingerprint,
        db_path=db_path,
    )

    return session_id


def insert_device(
    session_id: str,
    connected_at: str,
    drive_letter: Optional[str] = None,
    volume_name: Optional[str] = None,
    serial_number: Optional[str] = None,
    vid: Optional[str] = None,
    pid: Optional[str] = None,
    manufacturer: Optional[str] = None,
    capacity_bytes: Optional[int] = None,
    device_fingerprint: Optional[str] = None,
    db_path: str | None = None,
) -> int:
    """
    Insert a new device session row.

    Returns
    -------
    int
        The rowid of the inserted row.
    """
    engine = get_engine(db_path)
    params = dict(
        session_id=session_id,
        connected_at=connected_at,
        drive_letter=drive_letter,
        volume_name=volume_name,
        serial_number=serial_number,
        vid=vid,
        pid=pid,
        manufacturer=manufacturer,
        capacity_bytes=capacity_bytes,
        device_fingerprint=device_fingerprint,
    )
    with engine.begin() as conn:
        result = conn.execute(
            text(
                """
                INSERT INTO devices (
                    session_id, connected_at, drive_letter, volume_name,
                    serial_number, vid, pid, manufacturer, capacity_bytes, device_fingerprint
                ) VALUES (
                    :session_id, :connected_at, :drive_letter, :volume_name,
                    :serial_number, :vid, :pid, :manufacturer, :capacity_bytes, :device_fingerprint
                )
                """
            ),
            params,
        )
        rowid = result.lastrowid
    logger.debug("Inserted device session %s (rowid=%s)", session_id, rowid)
    return rowid


def update_device_disconnected(
    session_id: str,
    disconnected_at: Optional[str] = None,
    db_path: str | None = None,
) -> None:
    """
    Set disconnected_at for the given session_id.
    Defaults to the current UTC time if not supplied.
    """
    if disconnected_at is None:
        disconnected_at = _utcnow()
    engine = get_engine(db_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE devices SET disconnected_at = :ts WHERE session_id = :sid"
            ),
            {"ts": disconnected_at, "sid": session_id},
        )
    logger.debug("Marked device session %s as disconnected at %s", session_id, disconnected_at)


def get_device(session_id: str, db_path: str | None = None) -> Optional[Dict[str, Any]]:
    """Fetch a single device row by session_id."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT * FROM devices WHERE session_id = :sid"),
            {"sid": session_id},
        ).mappings().fetchone()
    return dict(row) if row else None


def list_devices(
    limit: int = 100,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return recent device sessions, newest first."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT * FROM devices ORDER BY connected_at DESC LIMIT :lim OFFSET :off"
            ),
            {"lim": limit, "off": offset},
        ).mappings().fetchall()
    return [dict(r) for r in rows]


# ===========================================================================
# FILE_EVENTS CRUD
# ===========================================================================

def insert_file_event(
    session_id: str,
    event_type: str,
    direction: str,
    src_path: str,
    event_time: Optional[str] = None,
    operation: Optional[str] = None,
    dst_path: Optional[str] = None,
    file_name: Optional[str] = None,
    file_size_bytes: Optional[int] = None,
    file_hash: Optional[str] = None,
    username: Optional[str] = None,
    process_name: Optional[str] = None,
    db_path: str | None = None,
) -> int:
    """
    Insert a file event row with automatic tamper-chain hashing.

    Returns
    -------
    int
        rowid of the new row.
    """
    if event_time is None:
        event_time = _utcnow()

    engine = get_engine(db_path)

    row_data = dict(
        session_id=session_id,
        event_time=event_time,
        event_type=event_type,
        direction=direction,
        operation=operation,
        src_path=src_path,
        dst_path=dst_path,
        file_name=file_name or (Path(src_path).name if src_path else None),
        file_size_bytes=file_size_bytes,
        file_hash=file_hash,
        username=username,
        process_name=process_name,
    )

    with engine.begin() as conn:
        prev_hash = _last_entry_hash(conn, session_id)
        entry_hash = _compute_entry_hash(row_data, prev_hash)

        result = conn.execute(
            text(
                """
                INSERT INTO file_events (
                    session_id, event_time, event_type, direction, operation,
                    src_path, dst_path, file_name, file_size_bytes, file_hash,
                    username, process_name, prev_hash, entry_hash
                ) VALUES (
                    :session_id, :event_time, :event_type, :direction, :operation,
                    :src_path, :dst_path, :file_name, :file_size_bytes, :file_hash,
                    :username, :process_name, :prev_hash, :entry_hash
                )
                """
            ),
            {**row_data, "prev_hash": prev_hash, "entry_hash": entry_hash},
        )
        rowid = result.lastrowid

    logger.debug(
        "Inserted file_event rowid=%s  type=%s  path=%s", rowid, event_type, src_path
    )
    return rowid


def list_file_events(
    session_id: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return file events, optionally filtered by session_id."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        if session_id:
            rows = conn.execute(
                text(
                    "SELECT * FROM file_events WHERE session_id = :sid "
                    "ORDER BY event_time DESC LIMIT :lim OFFSET :off"
                ),
                {"sid": session_id, "lim": limit, "off": offset},
            ).mappings().fetchall()
        else:
            rows = conn.execute(
                text(
                    "SELECT * FROM file_events "
                    "ORDER BY event_time DESC LIMIT :lim OFFSET :off"
                ),
                {"lim": limit, "off": offset},
            ).mappings().fetchall()
    return [dict(r) for r in rows]


def verify_tamper_chain(session_id: str, db_path: str | None = None) -> bool:
    """
    Walk the tamper chain for a session and verify each entry_hash.

    Returns True if all hashes are consistent, False if tampering is detected.
    """
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT * FROM file_events WHERE session_id = :sid ORDER BY id ASC"
            ),
            {"sid": session_id},
        ).mappings().fetchall()

    prev_hash: Optional[str] = None
    for row in rows:
        row_data = {
            k: v
            for k, v in dict(row).items()
            if k not in ("prev_hash", "entry_hash", "id", "created_at")
        }
        expected = _compute_entry_hash(row_data, prev_hash)
        if expected != row["entry_hash"]:
            logger.warning(
                "Tamper detected in file_events row id=%s (session %s)",
                row["id"],
                session_id,
            )
            return False
        prev_hash = row["entry_hash"]

    return True


# ===========================================================================
# ALERTS CRUD
# ===========================================================================

def insert_alert(
    rule_name: str,
    message: str,
    triggered_at: Optional[str] = None,
    event_id: Optional[int] = None,
    db_path: str | None = None,
) -> int:
    """Insert a new alert row. Returns the rowid."""
    if triggered_at is None:
        triggered_at = _utcnow()
    engine = get_engine(db_path)
    with engine.begin() as conn:
        result = conn.execute(
            text(
                """
                INSERT INTO alerts (rule_name, triggered_at, event_id, message)
                VALUES (:rule_name, :triggered_at, :event_id, :message)
                """
            ),
            dict(
                rule_name=rule_name,
                triggered_at=triggered_at,
                event_id=event_id,
                message=message,
            ),
        )
        rowid = result.lastrowid
    logger.info("Alert inserted: rule=%s  rowid=%s", rule_name, rowid)
    return rowid


def acknowledge_alert(alert_id: int, db_path: str | None = None) -> None:
    """Mark an alert as acknowledged."""
    engine = get_engine(db_path)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE alerts SET acknowledged = 1 WHERE id = :aid"),
            {"aid": alert_id},
        )


def list_alerts(
    unacknowledged_only: bool = False,
    limit: int = 100,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return alerts, optionally filtering to unacknowledged ones."""
    engine = get_engine(db_path)
    where = "WHERE acknowledged = 0 " if unacknowledged_only else ""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"SELECT * FROM alerts {where}"
                "ORDER BY triggered_at DESC LIMIT :lim OFFSET :off"
            ),
            {"lim": limit, "off": offset},
        ).mappings().fetchall()
    return [dict(r) for r in rows]


# ===========================================================================
# DASHBOARD QUERY HELPERS
# ===========================================================================

def get_stats(db_path: str | None = None) -> Dict[str, Any]:
    """Return aggregate statistics for the dashboard stats cards."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        total_events  = conn.execute(text("SELECT COUNT(*) FROM file_events")).scalar() or 0
        total_copies  = conn.execute(text("SELECT COUNT(*) FROM file_events WHERE operation='COPY'")).scalar() or 0
        total_moves   = conn.execute(text("SELECT COUNT(*) FROM file_events WHERE operation='MOVE'")).scalar() or 0
        total_deletes = conn.execute(text("SELECT COUNT(*) FROM file_events WHERE operation='DELETE'")).scalar() or 0
        total_devices = conn.execute(text("SELECT COUNT(*) FROM devices")).scalar() or 0
        last_activity = conn.execute(text("SELECT MAX(event_time) FROM file_events")).scalar()
    return {
        "total_events":      total_events,
        "total_copies":      total_copies,
        "total_moves":       total_moves,
        "total_deletes":     total_deletes,
        "total_devices_seen": total_devices,
        "last_activity":     last_activity,
    }


def get_active_device(db_path: str | None = None) -> Optional[Dict[str, Any]]:
    """Return the most-recently connected device that hasn't been disconnected."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT * FROM devices WHERE disconnected_at IS NULL "
                "ORDER BY connected_at DESC LIMIT 1"
            )
        ).mappings().fetchone()
    return dict(row) if row else None


def get_active_sessions(db_path: str | None = None) -> List[Dict[str, Any]]:
    """Retrieve all device sessions that are currently marked as active (disconnected_at IS NULL)."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT * FROM devices WHERE disconnected_at IS NULL")
        ).mappings().fetchall()
    return [dict(r) for r in rows]


def get_active_fingerprints(db_path: str | None = None) -> List[str]:
    """Return the device_fingerprint strings for all currently active/connected devices."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT DISTINCT device_fingerprint FROM devices WHERE disconnected_at IS NULL")
        ).fetchall()
    return [r[0] for r in rows if r[0]]




def _build_event_where(
    operation: Optional[str] = None,
    direction: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    session_id: Optional[str] = None,
) -> tuple[str, Dict[str, Any]]:
    """Build a WHERE clause and params dict for file_events queries."""
    conditions: List[str] = []
    params: Dict[str, Any] = {}
    if operation:
        conditions.append("operation = :operation")
        params["operation"] = operation
    if direction:
        conditions.append("direction = :direction")
        params["direction"] = direction
    if date_from:
        conditions.append("event_time >= :date_from")
        params["date_from"] = date_from
    if date_to:
        conditions.append("event_time <= :date_to")
        params["date_to"] = date_to + "T23:59:59"
    if search:
        conditions.append("file_name LIKE :search")
        params["search"] = f"%{search}%"
    if session_id:
        conditions.append("session_id = :session_id")
        params["session_id"] = session_id
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    return where, params


def get_events_filtered(
    operation: Optional[str] = None,
    direction: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 25,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return paginated, filtered file_events rows."""
    engine = get_engine(db_path)
    where, params = _build_event_where(operation, direction, date_from, date_to, search, session_id)
    params.update({"lim": limit, "off": offset})
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"SELECT * FROM file_events {where} ORDER BY event_time DESC LIMIT :lim OFFSET :off"),
            params,
        ).mappings().fetchall()
    return [dict(r) for r in rows]


def count_events_filtered(
    operation: Optional[str] = None,
    direction: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    session_id: Optional[str] = None,
    db_path: str | None = None,
) -> int:
    """Return the total count matching the given filters."""
    engine = get_engine(db_path)
    where, params = _build_event_where(operation, direction, date_from, date_to, search, session_id)
    with engine.connect() as conn:
        return conn.execute(
            text(f"SELECT COUNT(*) FROM file_events {where}"), params
        ).scalar() or 0


def list_devices_with_counts(
    limit: int = 100,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return physical devices grouped by device_fingerprint with total sessions and files."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT 
                  device_fingerprint,
                  MAX(drive_letter) as drive_letter,
                  MAX(volume_name) as volume_name,
                  MAX(serial_number) as serial_number,
                  MAX(manufacturer) as manufacturer,
                  MAX(capacity_bytes) as capacity_bytes,
                  COUNT(*) as total_sessions,
                  MAX(connected_at) as last_connected,
                  SUM(
                    (SELECT COUNT(*) FROM file_events fe 
                     WHERE fe.session_id = d.session_id)
                  ) as total_files
                FROM devices d
                GROUP BY device_fingerprint
                ORDER BY last_connected DESC
                LIMIT :lim OFFSET :off
                """
            ),
            {"lim": limit, "off": offset},
        ).mappings().fetchall()
    return [dict(r) for r in rows]


def list_device_sessions(
    fingerprint: str,
    limit: int = 100,
    offset: int = 0,
    db_path: str | None = None,
) -> List[Dict[str, Any]]:
    """Return all connection sessions for a specific device fingerprint."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT d.*, 
                  (SELECT COUNT(*) FROM file_events fe WHERE fe.session_id = d.session_id) AS file_count 
                FROM devices d 
                WHERE d.device_fingerprint = :fp
                ORDER BY d.connected_at DESC 
                LIMIT :lim OFFSET :off
                """
            ),
            {"fp": fingerprint, "lim": limit, "off": offset},
        ).mappings().fetchall()
    return [dict(r) for r in rows]


def get_all_events_for_export(db_path: str | None = None) -> List[Dict[str, Any]]:
    """Return every file_event row for CSV export."""
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT event_time, operation, direction, file_name, "
                "file_size_bytes, src_path, dst_path, username "
                "FROM file_events ORDER BY event_time DESC"
            )
        ).mappings().fetchall()
    return [dict(r) for r in rows]

# ===========================================================================
# DELETIONS
# ===========================================================================

def delete_file_event(event_id: int, db_path: str | None = None) -> bool:
    """Delete a single file event by ID. Returns True if a row was deleted."""
    engine = get_engine(db_path)
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM file_events WHERE id = :id"),
            {"id": event_id}
        )
        return result.rowcount > 0

def delete_device_by_fingerprint(fingerprint: str, db_path: str | None = None) -> bool:
    """
    Delete a device and ALL its associated sessions and file events.
    Returns True if at least one device row was deleted.
    """
    engine = get_engine(db_path)
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT session_id FROM devices WHERE device_fingerprint = :fp"),
            {"fp": fingerprint}
        ).fetchall()
        
        session_ids = [r[0] for r in rows]
        
        if session_ids:
            for sid in session_ids:
                conn.execute(
                    text("DELETE FROM file_events WHERE session_id = :sid"),
                    {"sid": sid}
                )
            
        result = conn.execute(
            text("DELETE FROM devices WHERE device_fingerprint = :fp"),
            {"fp": fingerprint}
        )
        return result.rowcount > 0


def update_event_operation(file_name: str, event_time: str, 
                            new_operation: str) -> bool:
    """
    Update the operation field of a recently inserted event.
    Used for COPY -> MOVE reclassification.
    Returns True if record found and updated.
    """
    try:
        engine = get_engine()
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """UPDATE file_events 
                       SET operation = :op
                       WHERE file_name = :fn 
                       AND event_time = :et
                       AND datetime(event_time) > datetime('now', '-30 seconds')"""
                ),
                {"op": new_operation, "fn": file_name, "et": event_time}
            )
            return result.rowcount > 0
    except Exception as e:
        logger.error("update_event_operation failed: %s", e)
        return False

