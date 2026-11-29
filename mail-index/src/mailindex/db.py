"""SQLite storage. One file, owner-only permissions."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import data_dir

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS folders (
    id            TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    path          TEXT NOT NULL,
    delta_link    TEXT,
    last_sync     TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id                  TEXT PRIMARY KEY,          -- Graph immutable id
    folder_id           TEXT,
    conversation_id     TEXT,
    internet_message_id TEXT,
    subject             TEXT,
    from_address        TEXT,
    from_name           TEXT,
    to_addresses        TEXT,                      -- JSON list
    cc_addresses        TEXT,                      -- JSON list
    received_at         TEXT,
    sent_at             TEXT,
    body_text           TEXT,
    body_truncated      INTEGER DEFAULT 0,
    web_link            TEXT,
    has_attachments     INTEGER DEFAULT 0,
    importance          TEXT,
    is_from_me          INTEGER DEFAULT 0,
    deleted             INTEGER DEFAULT 0,
    customer            TEXT,
    customer_source     TEXT,                      -- folder | domain | internal | model | none
    category            TEXT,
    summary             TEXT,
    is_noise            INTEGER DEFAULT 0,
    extraction_status   TEXT DEFAULT 'pending',    -- pending | done | noise | refused | error
    extraction_error    TEXT,
    extracted_at        TEXT,
    model               TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS ix_messages_received ON messages(received_at);
CREATE INDEX IF NOT EXISTS ix_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS ix_messages_status ON messages(extraction_status);

CREATE TABLE IF NOT EXISTS tasks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    key               TEXT UNIQUE NOT NULL,        -- message id + '#' + index
    message_id        TEXT REFERENCES messages(id),
    customer          TEXT,
    category          TEXT,
    type              TEXT NOT NULL,               -- my_action | needs_reply | assigned_to_others | risk | decision
    title             TEXT NOT NULL,
    owner             TEXT,
    owner_is_me       INTEGER DEFAULT 0,
    due_date          TEXT,
    due_basis         TEXT,
    priority          TEXT,                        -- P1 | P2 | P3
    confidence        TEXT,
    evidence          TEXT,
    suggested_message TEXT,
    status            TEXT NOT NULL,               -- todo | in_progress | waiting | done | logged
    status_source     TEXT DEFAULT 'auto',         -- auto | user
    done_reason       TEXT,
    created_at        TEXT,
    updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS ix_tasks_customer ON tasks(customer);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT,
    started_at  TEXT,
    finished_at TEXT,
    detail      TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db_path() -> Path:
    return data_dir() / "mailindex.db"


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    new = not path.exists()
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if new:
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return conn


def log_run(conn: sqlite3.Connection, kind: str, started: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO runs(kind, started_at, finished_at, detail) VALUES (?,?,?,?)",
        (kind, started, now_iso(), detail),
    )
    conn.commit()
