"""
tests/test_database.py
======================
Unit tests for db/database.py using an in-memory SQLite database.
No wmi, no Windows dependencies — runs on any platform.

Run with:
    pytest tests/test_database.py -v
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import pytest
from sqlalchemy import text

# ---------------------------------------------------------------------------
# We point get_engine() at ":memory:" by patching the settings import
# before the database module is loaded.
# ---------------------------------------------------------------------------
import sys
import os

# Ensure the project root is on sys.path so imports resolve correctly.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(scope="module")
def db_engine():
    """
    Create a fresh in-memory SQLite engine, initialise the schema, and
    return the engine.  Shared across all tests in the module.
    """
    # Reset the cached engine so we can point it at :memory:
    import db.database as db_mod
    db_mod._engine = None

    from sqlalchemy import create_engine
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    db_mod._engine = engine

    # Run schema.sql
    schema_path = PROJECT_ROOT / "db" / "schema.sql"
    sql_text = schema_path.read_text(encoding="utf-8")
    with engine.begin() as conn:
        for stmt in sql_text.split(";"):
            stmt = stmt.strip()
            if stmt:
                conn.execute(text(stmt))

    yield engine

    # Teardown — reset cached engine
    db_mod._engine = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _new_session_id() -> str:
    return str(uuid.uuid4())


# ===========================================================================
# devices table
# ===========================================================================

class TestInsertDevice:
    def test_basic_insert(self, db_engine):
        from db.database import insert_device, get_device
        sid = _new_session_id()
        rowid = insert_device(
            session_id=sid,
            connected_at=_utcnow(),
            drive_letter="E:",
            volume_name="MY_USB",
            serial_number="ABC123",
            vid="0951",
            pid="1666",
            manufacturer="Kingston",
            capacity_bytes=32_000_000_000,
        )
        assert isinstance(rowid, int)
        assert rowid > 0

        row = get_device(sid)
        assert row is not None
        assert row["session_id"] == sid
        assert row["drive_letter"] == "E:"
        assert row["volume_name"] == "MY_USB"
        assert row["serial_number"] == "ABC123"
        assert row["vid"] == "0951"
        assert row["pid"] == "1666"
        assert row["manufacturer"] == "Kingston"
        assert row["capacity_bytes"] == 32_000_000_000
        assert row["disconnected_at"] is None

    def test_null_fields_allowed(self, db_engine):
        from db.database import insert_device, get_device
        sid = _new_session_id()
        rowid = insert_device(session_id=sid, connected_at=_utcnow())
        assert rowid > 0
        row = get_device(sid)
        assert row["drive_letter"] is None
        assert row["volume_name"] is None

    def test_duplicate_session_id_raises(self, db_engine):
        from db.database import insert_device
        import sqlalchemy.exc
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            insert_device(session_id=sid, connected_at=_utcnow())


class TestUpdateDeviceDisconnected:
    def test_disconnected_at_is_set(self, db_engine):
        from db.database import insert_device, update_device_disconnected, get_device
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())

        ts = _utcnow()
        update_device_disconnected(session_id=sid, disconnected_at=ts)

        row = get_device(sid)
        assert row["disconnected_at"] == ts

    def test_defaults_to_utcnow(self, db_engine):
        from db.database import insert_device, update_device_disconnected, get_device
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())
        update_device_disconnected(session_id=sid)

        row = get_device(sid)
        assert row["disconnected_at"] is not None
        # Should look like an ISO timestamp
        assert "T" in row["disconnected_at"]


class TestListDevices:
    def test_returns_list(self, db_engine):
        from db.database import list_devices
        rows = list_devices(limit=10)
        assert isinstance(rows, list)

    def test_limit_respected(self, db_engine):
        from db.database import insert_device, list_devices
        for _ in range(5):
            insert_device(session_id=_new_session_id(), connected_at=_utcnow())
        rows = list_devices(limit=3)
        assert len(rows) <= 3


# ===========================================================================
# file_events table
# ===========================================================================

class TestInsertFileEvent:
    def _make_session(self):
        """Insert a device and return its session_id."""
        from db.database import insert_device
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())
        return sid

    def test_basic_insert(self, db_engine):
        from db.database import insert_file_event, list_file_events
        sid = self._make_session()
        rowid = insert_file_event(
            session_id=sid,
            event_type="CREATED",
            direction="COPY_OUT",
            src_path="E:\\secret.docx",
            file_name="secret.docx",
            file_size_bytes=204_800,
            file_hash="abc" * 21 + "ab",  # fake 64-char hex
            username="harman",
        )
        assert rowid > 0

        events = list_file_events(session_id=sid)
        assert len(events) == 1
        ev = events[0]
        assert ev["event_type"] == "CREATED"
        assert ev["direction"] == "COPY_OUT"
        assert ev["src_path"] == "E:\\secret.docx"
        assert ev["file_name"] == "secret.docx"
        assert ev["username"] == "harman"

    def test_entry_hash_computed(self, db_engine):
        from db.database import insert_file_event, list_file_events
        sid = self._make_session()
        insert_file_event(
            session_id=sid,
            event_type="MODIFIED",
            direction="ON_DEVICE",
            src_path="E:\\readme.txt",
        )
        events = list_file_events(session_id=sid)
        assert events[0]["entry_hash"] is not None
        assert len(events[0]["entry_hash"]) == 64  # SHA-256 hex

    def test_file_name_inferred_from_path(self, db_engine):
        from db.database import insert_file_event, list_file_events
        sid = self._make_session()
        insert_file_event(
            session_id=sid,
            event_type="DELETED",
            direction="ON_DEVICE",
            src_path="E:\\folder\\report.pdf",
        )
        events = list_file_events(session_id=sid)
        assert events[0]["file_name"] == "report.pdf"

    def test_prev_hash_chains(self, db_engine):
        """The second event's prev_hash must equal the first event's entry_hash."""
        from db.database import insert_file_event, list_file_events
        sid = self._make_session()
        insert_file_event(
            session_id=sid,
            event_type="CREATED",
            direction="COPY_OUT",
            src_path="E:\\a.txt",
        )
        insert_file_event(
            session_id=sid,
            event_type="CREATED",
            direction="COPY_OUT",
            src_path="E:\\b.txt",
        )
        # list_file_events returns newest-first; reverse for ascending order
        events = list(reversed(list_file_events(session_id=sid)))
        assert events[1]["prev_hash"] == events[0]["entry_hash"]


class TestVerifyTamperChain:
    def _make_session_with_events(self, n: int = 3):
        from db.database import insert_device, insert_file_event
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())
        for i in range(n):
            insert_file_event(
                session_id=sid,
                event_type="CREATED",
                direction="COPY_OUT",
                src_path=f"E:\\file_{i}.txt",
            )
        return sid

    def test_valid_chain_returns_true(self, db_engine):
        from db.database import verify_tamper_chain
        sid = self._make_session_with_events(3)
        assert verify_tamper_chain(sid) is True

    def test_tampered_chain_returns_false(self, db_engine):
        """Manually corrupt an entry_hash and verify detection."""
        from db.database import verify_tamper_chain, get_engine
        sid = self._make_session_with_events(2)

        engine = get_engine()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE file_events SET entry_hash = 'deadbeef' "
                    "WHERE session_id = :sid ORDER BY id ASC LIMIT 1"
                ),
                {"sid": sid},
            )

        assert verify_tamper_chain(sid) is False


class TestListFileEvents:
    def test_no_session_filter(self, db_engine):
        from db.database import list_file_events
        rows = list_file_events()
        assert isinstance(rows, list)

    def test_limit_respected(self, db_engine):
        from db.database import list_file_events
        rows = list_file_events(limit=2)
        assert len(rows) <= 2


# ===========================================================================
# alerts table
# ===========================================================================

class TestAlerts:
    def test_insert_alert(self, db_engine):
        from db.database import insert_alert, list_alerts
        rowid = insert_alert(
            rule_name="LARGE_TRANSFER",
            message="Transferred > 500 MB in one session.",
        )
        assert rowid > 0
        alerts = list_alerts()
        assert any(a["rule_name"] == "LARGE_TRANSFER" for a in alerts)

    def test_acknowledge_alert(self, db_engine):
        from db.database import insert_alert, acknowledge_alert, list_alerts
        rowid = insert_alert(rule_name="TEST_RULE", message="test")
        acknowledge_alert(rowid)

        unacked = list_alerts(unacknowledged_only=True)
        assert all(a["id"] != rowid for a in unacked)

    def test_unacknowledged_only_filter(self, db_engine):
        from db.database import insert_alert, acknowledge_alert, list_alerts
        r1 = insert_alert(rule_name="UNACKED", message="should appear")
        r2 = insert_alert(rule_name="ACKED", message="should not appear")
        acknowledge_alert(r2)

        unacked = list_alerts(unacknowledged_only=True)
        ids = [a["id"] for a in unacked]
        assert r1 in ids
        assert r2 not in ids

    def test_alert_with_event_id(self, db_engine):
        from db.database import insert_device, insert_file_event, insert_alert, list_alerts
        sid = _new_session_id()
        insert_device(session_id=sid, connected_at=_utcnow())
        ev_id = insert_file_event(
            session_id=sid,
            event_type="CREATED",
            direction="COPY_OUT",
            src_path="E:\\sensitive.key",
        )
        rowid = insert_alert(
            rule_name="SENSITIVE_FILE",
            message="Sensitive file copied.",
            event_id=ev_id,
        )
        alerts = list_alerts()
        match = next((a for a in alerts if a["id"] == rowid), None)
        assert match is not None
        assert match["event_id"] == ev_id


# ===========================================================================
# settings import smoke test
# ===========================================================================

class TestSettings:
    def test_settings_import(self):
        from config.settings import settings
        assert hasattr(settings, "DB_PATH")
        assert hasattr(settings, "DASHBOARD_PORT")
        assert settings.DASHBOARD_PORT == 8080
        assert "Desktop" in settings.WATCH_SYSTEM_FOLDERS
        assert "Documents" in settings.WATCH_SYSTEM_FOLDERS
        assert "Downloads" in settings.WATCH_SYSTEM_FOLDERS

    def test_log_level_uppercased(self):
        from config.settings import Settings
        s = Settings(LOG_LEVEL="debug")
        assert s.LOG_LEVEL == "DEBUG"
