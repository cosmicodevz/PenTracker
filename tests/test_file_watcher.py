"""
tests/test_file_watcher.py
==========================
Unit tests for agent/file_watcher.py and agent/event_logger.py.

All tests use temporary directories — no real USB drive required.
Run with:
    pytest tests/test_file_watcher.py -v
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
import threading
from pathlib import Path
from typing import Dict, List
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write(path: Path, content: bytes = b"hello world") -> None:
    path.write_bytes(content)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ===========================================================================
# compute_file_hash
# ===========================================================================

class TestComputeFileHash:
    def test_known_content(self, tmp_path):
        from agent.file_watcher import compute_file_hash
        p = tmp_path / "test.txt"
        content = b"pendrive-tracker test"
        p.write_bytes(content)
        assert compute_file_hash(str(p)) == hashlib.sha256(content).hexdigest()

    def test_missing_file_returns_none(self):
        from agent.file_watcher import compute_file_hash
        assert compute_file_hash("/nonexistent/path/file.bin") is None

    def test_large_file_is_chunked(self, tmp_path):
        """File larger than one 64 KB chunk still hashes correctly."""
        from agent.file_watcher import compute_file_hash
        content = b"X" * (3 * 65536)   # 192 KB
        p = tmp_path / "large.bin"
        p.write_bytes(content)
        assert compute_file_hash(str(p)) == hashlib.sha256(content).hexdigest()

    def test_empty_file(self, tmp_path):
        from agent.file_watcher import compute_file_hash
        p = tmp_path / "empty.txt"
        p.write_bytes(b"")
        assert compute_file_hash(str(p)) == hashlib.sha256(b"").hexdigest()


# ===========================================================================
# PenDriveEventHandler — unit tests (no real Observer)
# ===========================================================================

class TestPenDriveEventHandler:
    """Instantiate the handler directly without Observer."""

    def _make_handler(self, usb_root: str, tmp_path: Path):
        from agent.file_watcher import PenDriveEventHandler
        received: List[Dict] = []
        handler = PenDriveEventHandler(
            session_id="test-session-uuid",
            usb_root=usb_root,
            db_write_callback=received.append,
        )
        return handler, received

    def test_created_event_emitted(self, tmp_path):
        from watchdog.events import FileCreatedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        fpath = os.path.join(usb_root, "file.txt")
        Path(fpath).write_bytes(b"data")

        ev = FileCreatedEvent(fpath)
        handler.on_created(ev)

        assert len(received) == 1
        assert received[0]["event_type"] == "CREATED"
        assert received[0]["session_id"] == "test-session-uuid"
        assert received[0]["watch_location"] == "USB"
        assert received[0]["file_name"] == "file.txt"

    def test_deleted_event_no_hash(self, tmp_path):
        from watchdog.events import FileDeletedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        fpath = os.path.join(usb_root, "gone.txt")
        ev = FileDeletedEvent(fpath)
        handler.on_deleted(ev)

        assert received[0]["event_type"] == "DELETED"
        assert received[0]["file_hash"] is None   # file doesn't exist
        assert received[0]["file_size_bytes"] is None

    def test_modified_debounce_suppresses_rapid_duplicates(self, tmp_path):
        from watchdog.events import FileModifiedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        fpath = os.path.join(usb_root, "changing.txt")
        Path(fpath).write_bytes(b"v1")

        ev = FileModifiedEvent(fpath)
        handler.on_modified(ev)   # should pass through
        handler.on_modified(ev)   # debounced — within 2 s window
        handler.on_modified(ev)   # debounced

        assert len(received) == 1

    def test_modified_passes_after_debounce_window(self, tmp_path):
        from agent.file_watcher import PenDriveEventHandler, _DEBOUNCE_SECONDS
        from watchdog.events import FileModifiedEvent

        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        received: List[Dict] = []
        handler = PenDriveEventHandler(
            session_id="sid",
            usb_root=usb_root,
            db_write_callback=received.append,
        )

        fpath = os.path.join(usb_root, "slow.txt")
        Path(fpath).write_bytes(b"v1")

        ev = FileModifiedEvent(fpath)
        handler.on_modified(ev)

        # Manually backdate the debounce timestamp
        key = os.path.normcase(fpath)
        handler._debounce[key] -= _DEBOUNCE_SECONDS + 0.1

        Path(fpath).write_bytes(b"v2")
        handler.on_modified(ev)

        assert len(received) == 2

    def test_moved_event_renamed_type(self, tmp_path):
        from watchdog.events import FileMovedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        src = os.path.join(usb_root, "old.txt")
        dst = os.path.join(usb_root, "new.txt")
        Path(dst).write_bytes(b"renamed content")

        ev = FileMovedEvent(src, dst)
        handler.on_moved(ev)

        assert received[0]["event_type"] == "RENAMED"
        assert received[0]["dst_path"] == dst

    def test_directory_events_ignored(self, tmp_path):
        from watchdog.events import FileCreatedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        ev = FileCreatedEvent(os.path.join(usb_root, "subdir"))
        ev.is_directory = True
        handler.on_created(ev)

        assert len(received) == 0

    def test_system_folder_event_labelled_system(self, tmp_path):
        from watchdog.events import FileCreatedEvent
        usb_root = str(tmp_path / "usb")
        system_folder = str(tmp_path / "Desktop")
        os.makedirs(usb_root, exist_ok=True)
        os.makedirs(system_folder, exist_ok=True)

        handler, received = self._make_handler(usb_root, tmp_path)

        fpath = os.path.join(system_folder, "report.pdf")
        Path(fpath).write_bytes(b"pdf content")

        ev = FileCreatedEvent(fpath)
        handler.on_created(ev)

        assert received[0]["watch_location"] == "SYSTEM"

    def test_file_hash_computed_for_small_file(self, tmp_path):
        from watchdog.events import FileCreatedEvent
        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)
        handler, received = self._make_handler(usb_root, tmp_path)

        content = b"important document"
        fpath = os.path.join(usb_root, "doc.txt")
        Path(fpath).write_bytes(content)

        ev = FileCreatedEvent(fpath)
        handler.on_created(ev)

        assert received[0]["file_hash"] == _sha256(content)

    def test_callback_exception_does_not_crash_handler(self, tmp_path):
        from watchdog.events import FileCreatedEvent
        from agent.file_watcher import PenDriveEventHandler

        usb_root = str(tmp_path / "usb")
        os.makedirs(usb_root, exist_ok=True)

        def bad_callback(event):
            raise RuntimeError("DB exploded")

        handler = PenDriveEventHandler(
            session_id="sid",
            usb_root=usb_root,
            db_write_callback=bad_callback,
        )

        fpath = os.path.join(usb_root, "file.txt")
        Path(fpath).write_bytes(b"x")
        ev = FileCreatedEvent(fpath)
        handler.on_created(ev)   # should not raise


# ===========================================================================
# FileWatcher integration (uses real Observer threads + tmp dirs)
# ===========================================================================

class TestFileWatcherIntegration:
    """
    Starts real watchdog Observers against temporary directories.
    These are inherently timing-sensitive — we allow a short settle time.
    """

    SETTLE = 0.8   # seconds to let watchdog process events

    def test_usb_observer_detects_file_creation(self, tmp_path):
        from agent.file_watcher import FileWatcher

        usb_dir = tmp_path / "usb"
        usb_dir.mkdir()

        received: List[Dict] = []
        fw = FileWatcher(
            usb_path=str(usb_dir),
            session_id="int-session-1",
            system_folders=[],
            db_write_callback=received.append,
        )
        fw.start()
        time.sleep(0.2)

        (usb_dir / "test.txt").write_bytes(b"hello")
        time.sleep(self.SETTLE)

        fw.stop()
        events = [e for e in received if e["file_name"] == "test.txt"]
        assert any(e["event_type"] == "CREATED" for e in events)

    def test_system_observer_detects_creation(self, tmp_path):
        from agent.file_watcher import FileWatcher

        usb_dir = tmp_path / "usb"
        sys_dir = tmp_path / "Desktop"
        usb_dir.mkdir()
        sys_dir.mkdir()

        received: List[Dict] = []
        fw = FileWatcher(
            usb_path=str(usb_dir),
            session_id="int-session-2",
            system_folders=[str(sys_dir)],
            db_write_callback=received.append,
        )
        fw.start()
        time.sleep(0.2)

        (sys_dir / "report.docx").write_bytes(b"docx content")
        time.sleep(self.SETTLE)

        fw.stop()
        sys_events = [e for e in received if e["watch_location"] == "SYSTEM"]
        assert len(sys_events) >= 1
        assert sys_events[0]["file_name"] == "report.docx"

    def test_stop_is_safe_before_start(self):
        from agent.file_watcher import FileWatcher
        fw = FileWatcher(
            usb_path="Z:\\",
            session_id="no-start",
            system_folders=[],
            db_write_callback=lambda e: None,
        )
        fw.stop()   # should not raise

    def test_is_alive_true_while_running(self, tmp_path):
        from agent.file_watcher import FileWatcher
        usb_dir = tmp_path / "usb"
        usb_dir.mkdir()
        fw = FileWatcher(
            usb_path=str(usb_dir),
            session_id="alive-test",
            system_folders=[],
            db_write_callback=lambda e: None,
        )
        fw.start()
        assert fw.is_alive()
        fw.stop()
        assert not fw.is_alive()

    def test_deleted_file_event_captured(self, tmp_path):
        from agent.file_watcher import FileWatcher

        usb_dir = tmp_path / "usb"
        usb_dir.mkdir()
        target = usb_dir / "deleteme.txt"
        target.write_bytes(b"bye")

        received: List[Dict] = []
        fw = FileWatcher(
            usb_path=str(usb_dir),
            session_id="del-session",
            system_folders=[],
            db_write_callback=received.append,
        )
        fw.start()
        time.sleep(0.2)

        target.unlink()
        time.sleep(self.SETTLE)

        fw.stop()
        assert any(
            e["event_type"] == "DELETED" and e["file_name"] == "deleteme.txt"
            for e in received
        )


# ===========================================================================
# write_file_event (event_logger)
# ===========================================================================

class TestWriteFileEvent:
    """Tests write_file_event with a mocked insert_file_event."""

    def _sample_event(self) -> Dict:
        return {
            "session_id": "ev-session-uuid",
            "event_time": "2026-01-01T12:00:00.000",
            "event_type": "CREATED",
            "watch_location": "USB",
            "direction": "ON_DEVICE",
            "src_path": "E:\\secret.pdf",
            "dst_path": None,
            "file_name": "secret.pdf",
            "file_size_bytes": 204_800,
            "file_hash": "abc" * 21 + "ab",
            "username": "harman",
        }

    @patch("agent.event_logger.insert_file_event", return_value=42)
    def test_returns_rowid(self, mock_insert):
        from agent.event_logger import write_file_event
        rowid = write_file_event(self._sample_event())
        assert rowid == 42

    @patch("agent.event_logger.insert_file_event", return_value=1)
    def test_insert_called_with_correct_args(self, mock_insert):
        from agent.event_logger import write_file_event
        ev = self._sample_event()
        write_file_event(ev)
        mock_insert.assert_called_once()
        kwargs = mock_insert.call_args.kwargs
        assert kwargs["session_id"] == "ev-session-uuid"
        assert kwargs["event_type"] == "CREATED"
        assert kwargs["src_path"] == "E:\\secret.pdf"
        assert kwargs["file_name"] == "secret.pdf"
        assert kwargs["file_size_bytes"] == 204_800

    @patch("agent.event_logger.insert_file_event", side_effect=RuntimeError("DB down"))
    def test_db_failure_returns_none(self, mock_insert):
        from agent.event_logger import write_file_event
        result = write_file_event(self._sample_event())
        assert result is None  # error logged, not raised
