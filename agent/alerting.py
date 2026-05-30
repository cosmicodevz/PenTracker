"""
agent/alerting.py
=================
AlertEngine — evaluates correlated file events against configurable rules
and writes triggered alerts to the DB + terminal + Windows toast.

Rules:
  1. LARGE_TRANSFER   — file_size_bytes > MAX_TRANSFER_SIZE_MB * 1024^2
  2. BULK_TRANSFER    — >20 files in any 60-second window per session
  3. SENSITIVE_FILE   — file extension in sensitive list
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Optional

logger = logging.getLogger(__name__)


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _toast(title: str, message: str) -> None:
    """Fire a Windows desktop notification; silently ignore failures."""
    from config.settings import settings
    if not getattr(settings, "WINDOWS_NOTIFICATIONS_ENABLED", True):
        return
    try:
        from plyer import notification  # type: ignore
        notification.notify(
            title=title,
            message=message,
            app_name="PenDrive Tracker",
            timeout=5,
        )
    except Exception:  # noqa: BLE001
        pass


class AlertEngine:
    """
    Stateless per-rule checker.  Thread-safe — call check() from any thread.

    Parameters
    ----------
    alert_threshold_mb:
        Override the MAX_TRANSFER_SIZE_MB from settings (useful for testing).
    """

    def __init__(self, alert_threshold_mb: Optional[float] = None) -> None:
        from config.settings import settings
        self._threshold_bytes = (
            alert_threshold_mb if alert_threshold_mb is not None
            else settings.MAX_TRANSFER_SIZE_MB
        ) * 1024 * 1024

        self._sensitive_exts = {
            e.lower() for e in getattr(settings, "SENSITIVE_EXTENSIONS", [
                ".pdf", ".docx", ".xlsx", ".db", ".sql",
                ".zip", ".rar", ".exe", ".pem", ".key",
            ])
        }

        # Bulk-transfer window: {session_id: deque of monotonic timestamps}
        self._session_ts: Dict[str, Deque[float]] = defaultdict(deque)
        self._BULK_WINDOW = 60.0   # seconds
        self._BULK_LIMIT  = 20

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        logger.info("AlertEngine started.")

    def stop(self) -> None:
        logger.info("AlertEngine stopped.")

    def check(self, event: Dict[str, Any]) -> None:
        """Evaluate all rules against *event*.  Never raises."""
        try:
            self._rule_large_transfer(event)
            self._rule_bulk_transfer(event)
            self._rule_sensitive_file(event)
        except Exception as exc:  # noqa: BLE001
            logger.error("AlertEngine.check error: %s", exc, exc_info=True)

    # ------------------------------------------------------------------
    # Rules
    # ------------------------------------------------------------------

    def _rule_large_transfer(self, event: Dict[str, Any]) -> None:
        size = event.get("file_size_bytes")
        if size is None or size <= self._threshold_bytes:
            return
        fname = event.get("file_name", "unknown")
        size_mb = size / (1024 * 1024)
        msg = f"Large file transfer: {fname} ({size_mb:.1f} MB)"
        self._fire("LARGE_TRANSFER", msg, event)

    def _rule_bulk_transfer(self, event: Dict[str, Any]) -> None:
        import time
        session_id = event.get("session_id", "")
        if not session_id:
            return

        now = time.monotonic()
        q = self._session_ts[session_id]
        q.append(now)

        # Remove timestamps older than the window
        cutoff = now - self._BULK_WINDOW
        while q and q[0] < cutoff:
            q.popleft()

        if len(q) == self._BULK_LIMIT + 1:  # Fire exactly once at threshold
            msg = (
                f"Bulk transfer detected: {len(q)} files "
                f"in {self._BULK_WINDOW:.0f} seconds"
            )
            self._fire("BULK_TRANSFER", msg, event)

    def _rule_sensitive_file(self, event: Dict[str, Any]) -> None:
        fname = event.get("file_name") or ""
        ext = os.path.splitext(fname)[1].lower()
        if ext not in self._sensitive_exts:
            return
        msg = f"Sensitive file type transferred: {fname}"
        self._fire("SENSITIVE_FILE", msg, event)

    # ------------------------------------------------------------------
    # Internal — fire alert
    # ------------------------------------------------------------------

    def _fire(
        self,
        rule_name: str,
        message: str,
        event: Dict[str, Any],
    ) -> None:
        # Terminal output
        print(f"\033[91m[ALERT]\033[0m {rule_name} | {message}", flush=True)
        logger.warning("Alert fired: %s — %s", rule_name, message)

        # Persist to DB
        try:
            from db.database import insert_alert
            insert_alert(
                rule_name=rule_name,
                message=message,
                triggered_at=_utcnow(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to insert alert: %s", exc)

        # Windows toast notification
        _toast(f"PenDrive Tracker — {rule_name}", message)
