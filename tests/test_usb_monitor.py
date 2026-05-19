"""
tests/test_usb_monitor.py
=========================
Unit tests for agent/usb_monitor.py.

These tests mock out WMI so they run on any platform (Linux CI, etc.)
and verify:
  - Callback contract
  - Session-ID assignment and tracking
  - DB insert/disconnect calls
  - Graceful handling of missing WMI (stub mode)
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Dict, List
from unittest.mock import MagicMock, patch, call

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------

def _make_monitor(on_connected=None, on_disconnected=None):
    """Return a USBMonitor with callbacks, WMI imports already mocked."""
    from agent.usb_monitor import USBMonitor
    return USBMonitor(
        on_device_connected=on_connected,
        on_device_disconnected=on_disconnected,
        poll_interval_ms=100,
    )


# ---------------------------------------------------------------------------
# Tests for _query_disk_drive / _query_volume
# ---------------------------------------------------------------------------

class TestQueryHelpers:
    """Test WMI query helper functions in isolation."""

    def test_query_disk_drive_no_logical_disk(self):
        """When WMI returns no logical disk, result should be all-None."""
        from agent.usb_monitor import _query_disk_drive
        mock_c = MagicMock()
        mock_c.Win32_LogicalDisk.return_value = []
        result = _query_disk_drive(mock_c, "Z:")
        assert result["serial_number"] is None
        assert result["vid"] is None
        assert result["pid"] is None

    def test_query_volume_returns_label(self):
        """Volume label and capacity should be extracted from Win32_Volume."""
        from agent.usb_monitor import _query_volume
        mock_vol = MagicMock()
        mock_vol.Label = "MY_DRIVE"
        mock_vol.Capacity = "32000000000"
        mock_c = MagicMock()
        mock_c.Win32_Volume.return_value = [mock_vol]
        result = _query_volume(mock_c, "E:")
        assert result["volume_name"] == "MY_DRIVE"
        assert result["capacity_bytes"] == 32_000_000_000

    def test_query_volume_empty_label_becomes_none(self):
        from agent.usb_monitor import _query_volume
        mock_vol = MagicMock()
        mock_vol.Label = "   "
        mock_vol.Capacity = None
        mock_c = MagicMock()
        mock_c.Win32_Volume.return_value = [mock_vol]
        result = _query_volume(mock_c, "E:")
        assert result["volume_name"] is None
        assert result["capacity_bytes"] is None

    def test_query_volume_wmi_exception_returns_defaults(self):
        from agent.usb_monitor import _query_volume
        mock_c = MagicMock()
        mock_c.Win32_Volume.side_effect = RuntimeError("WMI boom")
        result = _query_volume(mock_c, "E:")
        assert result["volume_name"] is None


# ---------------------------------------------------------------------------
# Tests for USBMonitor
# ---------------------------------------------------------------------------

class TestUSBMonitor:
    """Tests that mock WMI and DB internals."""

    def test_initial_state_no_active_sessions(self):
        monitor = _make_monitor()
        assert monitor.active_sessions() == {}

    def test_stop_sets_event(self):
        monitor = _make_monitor()
        assert not monitor._stop_event.is_set()
        monitor.stop()
        assert monitor._stop_event.is_set()

    @patch("agent.usb_monitor.insert_device")
    @patch("agent.usb_monitor._query_volume")
    @patch("agent.usb_monitor._query_disk_drive")
    def test_handle_connect_calls_db_and_callback(
        self, mock_disk, mock_vol, mock_insert
    ):
        """
        _handle_connect should:
        1. Call insert_device with the right kwargs
        2. Store the session in _active_sessions
        3. Call the on_device_connected callback with (session_id, drive_letter)
        """
        mock_disk.return_value = {
            "serial_number": "SN001",
            "manufacturer": "Kingston",
            "model": "DataTraveler",
            "capacity_bytes": 64_000_000_000,
            "interface_type": "USB",
            "vid": "0951",
            "pid": "1666",
        }
        mock_vol.return_value = {
            "volume_name": "HARMAN_USB",
            "capacity_bytes": 64_000_000_000,
        }
        mock_insert.return_value = 1

        connected_calls: List[tuple] = []

        def on_conn(session_id, drive_letter):
            connected_calls.append((session_id, drive_letter))

        monitor = _make_monitor(on_connected=on_conn)
        fake_wmi = MagicMock()

        monitor._handle_connect(fake_wmi, "E:\\")

        # DB insert should have been called
        assert mock_insert.called
        call_kwargs = mock_insert.call_args.kwargs
        assert call_kwargs["drive_letter"] == "E:"
        assert call_kwargs["volume_name"] == "HARMAN_USB"
        assert call_kwargs["vid"] == "0951"
        assert call_kwargs["serial_number"] == "SN001"

        # Session should be tracked
        sessions = monitor.active_sessions()
        assert "E:" in sessions
        session_id = sessions["E:"]
        assert len(session_id) == 36  # UUID4 format

        # Callback should have fired
        assert len(connected_calls) == 1
        assert connected_calls[0] == (session_id, "E:")

    @patch("agent.usb_monitor.update_device_disconnected")
    @patch("agent.usb_monitor.insert_device")
    @patch("agent.usb_monitor._query_volume")
    @patch("agent.usb_monitor._query_disk_drive")
    def test_handle_disconnect_calls_db_and_callback(
        self, mock_disk, mock_vol, mock_insert, mock_update
    ):
        mock_disk.return_value = {k: None for k in
            ["serial_number", "manufacturer", "model",
             "capacity_bytes", "interface_type", "vid", "pid"]}
        mock_vol.return_value = {"volume_name": None, "capacity_bytes": None}
        mock_insert.return_value = 1

        disconnected_calls: List[str] = []

        def on_disc(session_id):
            disconnected_calls.append(session_id)

        monitor = _make_monitor(on_disconnected=on_disc)
        fake_wmi = MagicMock()

        # Simulate connect then disconnect
        monitor._handle_connect(fake_wmi, "F:\\")
        stored_sid = monitor.active_sessions()["F:"]

        monitor._handle_disconnect("F:\\")

        # Session should be removed
        assert "F:" not in monitor.active_sessions()

        # DB update called with correct session_id
        assert mock_update.called
        update_kwargs = mock_update.call_args.kwargs
        assert update_kwargs["session_id"] == stored_sid

        # Callback fired
        assert disconnected_calls == [stored_sid]

    def test_disconnect_unknown_drive_is_safe(self):
        """Disconnecting a drive with no active session should not crash."""
        monitor = _make_monitor()
        # Should not raise
        monitor._handle_disconnect("Z:\\")
        assert monitor.active_sessions() == {}

    @patch("agent.usb_monitor.insert_device")
    @patch("agent.usb_monitor._query_volume")
    @patch("agent.usb_monitor._query_disk_drive")
    def test_each_connect_gets_unique_session_id(
        self, mock_disk, mock_vol, mock_insert
    ):
        mock_disk.return_value = {k: None for k in
            ["serial_number", "manufacturer", "model",
             "capacity_bytes", "interface_type", "vid", "pid"]}
        mock_vol.return_value = {"volume_name": None, "capacity_bytes": None}
        mock_insert.return_value = 1

        session_ids: List[str] = []

        def on_conn(sid, letter):
            session_ids.append(sid)

        monitor = _make_monitor(on_connected=on_conn)
        fake_wmi = MagicMock()

        monitor._handle_connect(fake_wmi, "E:\\")
        monitor._handle_disconnect("E:\\")
        monitor._handle_connect(fake_wmi, "E:\\")

        assert len(session_ids) == 2
        assert session_ids[0] != session_ids[1]

    @patch("agent.usb_monitor.insert_device", side_effect=RuntimeError("DB down"))
    @patch("agent.usb_monitor._query_volume")
    @patch("agent.usb_monitor._query_disk_drive")
    def test_db_error_does_not_crash_monitor(
        self, mock_disk, mock_vol, mock_insert
    ):
        """A DB failure during connect should be logged, not raised."""
        mock_disk.return_value = {k: None for k in
            ["serial_number", "manufacturer", "model",
             "capacity_bytes", "interface_type", "vid", "pid"]}
        mock_vol.return_value = {"volume_name": None, "capacity_bytes": None}

        monitor = _make_monitor()
        fake_wmi = MagicMock()
        # Should not propagate the RuntimeError
        monitor._handle_connect(fake_wmi, "G:\\")

    @patch("agent.usb_monitor.insert_device")
    @patch("agent.usb_monitor._query_volume")
    @patch("agent.usb_monitor._query_disk_drive")
    def test_callback_exception_does_not_crash_monitor(
        self, mock_disk, mock_vol, mock_insert
    ):
        """A raising callback should not kill the monitor."""
        mock_disk.return_value = {k: None for k in
            ["serial_number", "manufacturer", "model",
             "capacity_bytes", "interface_type", "vid", "pid"]}
        mock_vol.return_value = {"volume_name": None, "capacity_bytes": None}
        mock_insert.return_value = 1

        def bad_callback(sid, letter):
            raise ValueError("callback exploded")

        monitor = _make_monitor(on_connected=bad_callback)
        fake_wmi = MagicMock()
        # Should not raise
        monitor._handle_connect(fake_wmi, "H:\\")


# ---------------------------------------------------------------------------
# Stub-mode test (no wmi installed)
# ---------------------------------------------------------------------------

class TestStubMode:
    def test_start_without_wmi_logs_error(self, caplog):
        """When wmi is unavailable, start() should log an error and return."""
        import agent.usb_monitor as mod
        original = mod._WMI_AVAILABLE
        mod._WMI_AVAILABLE = False
        try:
            import logging
            with caplog.at_level(logging.ERROR, logger="agent.usb_monitor"):
                monitor = _make_monitor()
                monitor.start()   # Should return immediately, not block
        finally:
            mod._WMI_AVAILABLE = original

        assert any("wmi package" in rec.message for rec in caplog.records)
