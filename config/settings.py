"""
config/settings.py
==================
Centralised configuration for pendrive-tracker.

All values can be overridden via environment variables or a .env file
placed in the project root.  Uses pydantic-settings for validation.

Usage
-----
    from config.settings import settings

    print(settings.DB_PATH)
    print(settings.DASHBOARD_PORT)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------------------
import sys
import io

class DummyStream(io.StringIO):
    def write(self, s):
        pass
    def flush(self):
        pass
    def isatty(self):
        return False

if sys.stdout is None:
    sys.stdout = DummyStream()
if sys.stderr is None:
    sys.stderr = DummyStream()

def get_base_path():
    if getattr(sys, 'frozen', False):
        # Running as PyInstaller .exe
        return os.path.dirname(sys.executable)
    else:
        # Running as Python script
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BASE_PATH = get_base_path()
_PROJECT_ROOT = Path(BASE_PATH)

def get_resource_path():
    if getattr(sys, 'frozen', False):
        # Bundled resources are unpacked into sys._MEIPASS
        return getattr(sys, '_MEIPASS', BASE_PATH)
    else:
        return BASE_PATH

RESOURCE_PATH = get_resource_path()


class Settings(BaseSettings):
    """
    Application settings.

    Environment variable names are the same as the field names (uppercase).
    A `.env` file in the project root is automatically loaded if present.
    """

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------
    DB_PATH: str = str(_PROJECT_ROOT / "db" / "pendrive_tracker.db")
    """Absolute path to the SQLite database file."""

    # ------------------------------------------------------------------
    # File-system monitoring
    # ------------------------------------------------------------------
    WATCH_SYSTEM_FOLDERS: List[str] = ["Desktop", "Documents", "Downloads"]
    """
    User-profile sub-folders to watch for copy-in / copy-out events.
    These are resolved relative to each logged-on user's home directory.
    """

    WATCH_EXTENSIONS_BLACKLIST: List[str] = []
    """
    File extensions (e.g. [".tmp", ".lnk"]) to suppress from file_events.
    Empty list means all extensions are recorded.
    """

    # ------------------------------------------------------------------
    # Alert thresholds
    # ------------------------------------------------------------------
    MAX_TRANSFER_SIZE_MB: float = 500.0
    """
    Cumulative bytes transferred in a single session (MB) above which an
    LARGE_TRANSFER alert is triggered.
    """

    SENSITIVE_EXTENSIONS: List[str] = [
        ".docx", ".xlsx", ".pdf", ".pptx", ".csv",
        ".zip", ".7z", ".rar", ".key", ".pem",
    ]
    """File extensions that trigger a SENSITIVE_FILE_COPIED alert."""

    # ------------------------------------------------------------------
    # E-mail alerts  (optional — leave blank to disable)
    # ------------------------------------------------------------------
    ALERT_EMAIL: Optional[str] = None
    """Recipient e-mail address for alert notifications."""

    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_USE_TLS: bool = True
    SMTP_FROM: Optional[str] = None
    """Sender address — defaults to SMTP_USER if left blank."""

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------
    DASHBOARD_HOST: str = "127.0.0.1"
    DASHBOARD_PORT: int = 8080
    DASHBOARD_RELOAD: bool = False
    """Enable uvicorn auto-reload (dev mode only)."""

    # ------------------------------------------------------------------
    # Tracking Status
    # ------------------------------------------------------------------
    TRACKING_ENABLED: bool = True
    """Whether USB device insertion and file tracking are enabled globally."""

    # ------------------------------------------------------------------
    # Windows Desktop Notifications
    # ------------------------------------------------------------------
    WINDOWS_NOTIFICATIONS_ENABLED: bool = True
    """Whether native Windows balloon/banner alerts are enabled globally."""

    # ------------------------------------------------------------------

    # Logging
    # ------------------------------------------------------------------
    LOG_LEVEL: str = "INFO"
    """Python logging level: DEBUG | INFO | WARNING | ERROR | CRITICAL."""

    LOG_FILE: Optional[str] = str(_PROJECT_ROOT / "logs" / "pendrive_tracker.log")
    """
    Path to a rotating log file.  Set to empty string or null to log to
    stdout only.
    """

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------
    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _uppercase_log_level(cls, v: str) -> str:
        return v.upper()

    @field_validator("WATCH_SYSTEM_FOLDERS", "WATCH_EXTENSIONS_BLACKLIST",
                     "SENSITIVE_EXTENSIONS", mode="before")
    @classmethod
    def _coerce_list(cls, v):
        """Accept a comma-separated string as well as a real list."""
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    # ------------------------------------------------------------------
    # Convenience helpers
    # ------------------------------------------------------------------
    @property
    def smtp_from_address(self) -> Optional[str]:
        """Effective sender address."""
        return self.SMTP_FROM or self.SMTP_USER

    @property
    def db_dir(self) -> Path:
        return Path(self.DB_PATH).parent

    @property
    def log_dir(self) -> Optional[Path]:
        if self.LOG_FILE:
            return Path(self.LOG_FILE).parent
        return None


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------
settings = Settings()
