-- =============================================================================
-- pendrive-tracker  ·  Database Schema
-- SQLite 3  ·  All timestamps stored as ISO-8601 UTC strings
-- =============================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- 1. devices
--    One row per USB session (insert on connect, update on disconnect).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS devices (
    id               INTEGER  PRIMARY KEY AUTOINCREMENT,
    session_id       TEXT     NOT NULL UNIQUE,          -- UUID v4
    connected_at     TEXT     NOT NULL,                 -- ISO-8601 UTC
    disconnected_at  TEXT,                              -- NULL while plugged in
    drive_letter     TEXT,                              -- e.g. "E:"
    volume_name      TEXT,                              -- label on the volume
    serial_number    TEXT,                              -- disk serial from OS
    vid              TEXT,                              -- USB Vendor ID  (hex)
    pid              TEXT,                              -- USB Product ID (hex)
    manufacturer     TEXT,
    capacity_bytes   INTEGER,
    device_fingerprint TEXT,                            -- links sessions of same device
    created_at       TEXT     NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_devices_session_id   ON devices (session_id);
CREATE INDEX IF NOT EXISTS idx_devices_connected_at ON devices (connected_at);

-- ---------------------------------------------------------------------------
-- 2. file_events
--    One row per file-system operation detected on the mounted volume.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS file_events (
    id              INTEGER  PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT     NOT NULL REFERENCES devices(session_id),
    event_time      TEXT     NOT NULL,                  -- ISO-8601 UTC
    event_type      TEXT     NOT NULL,                  -- CREATED | MODIFIED | DELETED | MOVED
    direction       TEXT     NOT NULL,                  -- COPY_IN | COPY_OUT | ON_DEVICE
    operation       TEXT,                               -- extra OS-level op label
    src_path        TEXT,                               -- full source path
    dst_path        TEXT,                               -- full destination path (MOVED)
    file_name       TEXT,
    file_size_bytes INTEGER,
    file_hash       TEXT,                               -- SHA-256 of file content
    username        TEXT,                               -- Windows user at event time
    process_name    TEXT,                               -- originating process if detectable
    prev_hash       TEXT,                               -- SHA-256 of previous file_events row
    entry_hash      TEXT,                               -- SHA-256(all fields) for tamper chain
    created_at      TEXT     NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_file_events_session_id  ON file_events (session_id);
CREATE INDEX IF NOT EXISTS idx_file_events_event_time  ON file_events (event_time);
CREATE INDEX IF NOT EXISTS idx_file_events_event_type  ON file_events (event_type);
CREATE INDEX IF NOT EXISTS idx_file_events_file_name   ON file_events (file_name);

-- ---------------------------------------------------------------------------
-- 3. alerts
--    One row per triggered alert rule.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS alerts (
    id            INTEGER  PRIMARY KEY AUTOINCREMENT,
    rule_name     TEXT     NOT NULL,
    triggered_at  TEXT     NOT NULL,                    -- ISO-8601 UTC
    event_id      INTEGER  REFERENCES file_events(id),  -- causative event (nullable)
    message       TEXT,
    acknowledged  INTEGER  NOT NULL DEFAULT 0,           -- 0 = false, 1 = true
    created_at    TEXT     NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_alerts_rule_name    ON alerts (rule_name);
CREATE INDEX IF NOT EXISTS idx_alerts_triggered_at ON alerts (triggered_at);
CREATE INDEX IF NOT EXISTS idx_alerts_acknowledged ON alerts (acknowledged);
