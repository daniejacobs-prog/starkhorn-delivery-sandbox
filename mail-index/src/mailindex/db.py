"""SQLite storage. One file, owner-only permissions."""

from __future__ import annotations

import contextlib
import fcntl
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .config import data_dir

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS folders (
    id            TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    path          TEXT NOT NULL,
    is_priority   INTEGER DEFAULT 0,
    delta_link    TEXT,          -- set when a pass completes
    page_link     TEXT,          -- next page of an unfinished pass (resume point)
    generation    INTEGER DEFAULT 0,
    full_pass     INTEGER DEFAULT 0,   -- 1 while a full (non-delta) pass is in progress
    last_sync     TEXT,
    last_error    TEXT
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
    body_text           TEXT,                      -- full text, kept for search
    unique_body         TEXT,                      -- only what is new in this message
    web_link            TEXT,
    has_attachments     INTEGER DEFAULT 0,
    attachments_status  TEXT DEFAULT 'none',       -- none | pending | done
    attachments_error   TEXT,
    att_attempts        INTEGER DEFAULT 0,
    importance          TEXT,
    is_from_me          INTEGER DEFAULT 0,
    is_priority         INTEGER DEFAULT 0,
    is_noise            INTEGER DEFAULT 0,
    deleted             INTEGER DEFAULT 0,
    seen_gen            INTEGER DEFAULT 0,
    customer            TEXT,
    customer_source     TEXT,                      -- folder | domain | internal | model | none
    category            TEXT,
    project             TEXT,
    summary             TEXT,
    extraction_status   TEXT DEFAULT 'pending',    -- pending | batched | done | duplicate | noise | refused | error
    extraction_error    TEXT,
    attempts            INTEGER DEFAULT 0,
    needs_fallback      INTEGER DEFAULT 0,         -- declined in a batch: retry synchronously with fallbacks
    duplicate_of        TEXT,
    batch_id            TEXT,
    extracted_at        TEXT,
    model               TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS ix_messages_received ON messages(received_at);
CREATE INDEX IF NOT EXISTS ix_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS ix_messages_status ON messages(extraction_status);
CREATE INDEX IF NOT EXISTS ix_messages_imid ON messages(internet_message_id);
CREATE INDEX IF NOT EXISTS ix_messages_folder ON messages(folder_id, seen_gen);

CREATE TABLE IF NOT EXISTS attachments (
    id           TEXT PRIMARY KEY,                 -- Graph attachment id
    message_id   TEXT REFERENCES messages(id),
    name         TEXT,
    content_type TEXT,
    size         INTEGER,
    is_inline    INTEGER DEFAULT 0,
    kind         TEXT,                             -- fileAttachment | itemAttachment | referenceAttachment
    sha256       TEXT,
    path         TEXT,                             -- local copy (only files the model reads directly)
    status       TEXT,                             -- extracted | native | unsupported | too_large | skipped_inline
                                                   -- | skipped_small_image | reference_link | rejected_by_api | error
    text         TEXT,                             -- full extracted text (search)
    profile      TEXT,                             -- compact view sent to the model for large tables
    summary      TEXT,                             -- the model's one-line summary
    created_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_att_message ON attachments(message_id);
CREATE INDEX IF NOT EXISTS ix_att_sha ON attachments(sha256);

CREATE TABLE IF NOT EXISTS signals (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    key               TEXT UNIQUE NOT NULL,        -- message id + '#' + index
    message_id        TEXT REFERENCES messages(id),
    customer          TEXT,
    project           TEXT,
    category          TEXT,
    type              TEXT NOT NULL,               -- my_action | request | waiting_on | risk | dependency
                                                   -- | decision | relationship | opportunity
    title             TEXT NOT NULL,
    owner             TEXT,
    owner_is_me       INTEGER DEFAULT 0,
    counterparty      TEXT,
    due_date          TEXT,
    due_basis         TEXT,
    impact            TEXT,                        -- high | medium | low
    blocked_by        TEXT,
    sentiment         TEXT,
    confidence        TEXT,
    evidence          TEXT,
    evidence_verified INTEGER DEFAULT 1,
    score             INTEGER,
    score_detail      TEXT,
    priority          TEXT,                        -- P1 | P2 | P3 (computed)
    priority_override TEXT,                        -- set by you; wins over the computed value
    horizon           TEXT,                        -- now | next | later
    escalate          INTEGER DEFAULT 0,
    suggested_message TEXT,
    status            TEXT NOT NULL,               -- todo | in_progress | waiting | done | logged | archived | rejected
    status_source     TEXT DEFAULT 'auto',         -- auto | user
    done_reason       TEXT,
    done_at           TEXT,
    created_at        TEXT,
    updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS ix_signals_status ON signals(status);
CREATE INDEX IF NOT EXISTS ix_signals_customer ON signals(customer);
CREATE INDEX IF NOT EXISTS ix_signals_message ON signals(message_id);

CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id  INTEGER REFERENCES signals(id),
    action     TEXT,                               -- confirmed | rejected | edited | done | reopened
    reason     TEXT,
    at         TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id          TEXT PRIMARY KEY,
    subject     TEXT,
    start_at    TEXT,
    end_at      TEXT,
    location    TEXT,
    organizer   TEXT,
    attendees   TEXT,                              -- JSON list of addresses
    customer    TEXT,
    web_link    TEXT,
    is_cancelled INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS batches (
    id          TEXT PRIMARY KEY,
    created_at  TEXT,
    requests    INTEGER,
    status      TEXT,                              -- in_progress | collected | lost
    collected_at TEXT
);

CREATE TABLE IF NOT EXISTS batch_items (
    custom_id   TEXT PRIMARY KEY,
    batch_id    TEXT,
    message_ids TEXT,                              -- JSON list, in the order sent
    refs        TEXT                               -- JSON ref labels used in the request
);

CREATE TABLE IF NOT EXISTS usage (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    at                 TEXT,
    mode               TEXT,                       -- sync | batch | draft | ask
    messages           INTEGER,
    input_tokens       INTEGER,
    output_tokens      INTEGER,
    cache_read_tokens  INTEGER,
    cache_write_tokens INTEGER
);

-- Full-text search over email, attachment and signal text.
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
    kind UNINDEXED, ref_id UNINDEXED, message_id UNINDEXED, title, body,
    tokenize = 'porter unicode61'
);
-- (kind, ref_id) -> search rowid, so re-indexing deletes by rowid instead of scanning the index.
CREATE TABLE IF NOT EXISTS search_map (
    kind   TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    PRIMARY KEY (kind, ref_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT,
    started_at  TEXT,
    finished_at TEXT,
    detail      TEXT
);
"""


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def db_path() -> Path:
    return data_dir() / "mailindex.db"


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    new = not path.exists()
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    existing = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone()
    if existing:
        migrate(conn)  # bring an older database up to date before the current schema is applied
        conn.executescript(SCHEMA)
    else:
        conn.executescript(SCHEMA)  # a new database is created at the current version
        conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
        conn.commit()
    if new:
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    return conn


SCHEMA_VERSION = 1
# Future schema changes: add an entry {version: [SQL, ...]}; they run once, in order.
MIGRATIONS: dict[int, list[str]] = {}


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current > SCHEMA_VERSION:
        raise SystemExit(f"This database was written by a newer mailindex (schema {current}). Upgrade first.")
    for version in range(max(current, 0) + 1, SCHEMA_VERSION + 1):
        for stmt in MIGRATIONS.get(version, []):
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {int(version)}")
    conn.commit()


@contextmanager
def single_instance(name: str = "pipeline"):
    """Stop two sync/extract jobs (e.g. launchd plus a manual run) paying for the same work."""
    path = data_dir() / f"{name}.lock"
    with path.open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another mailindex job is already running; try again shortly.") from None
        yield


def index_text(conn: sqlite3.Connection, kind: str, ref_id: str, message_id: str, title: str, body: str) -> None:
    old = conn.execute("SELECT row_id FROM search_map WHERE kind = ? AND ref_id = ?", (kind, ref_id)).fetchone()
    if old:
        conn.execute("DELETE FROM search WHERE rowid = ?", (old[0],))
    cur = conn.execute(
        "INSERT INTO search(kind, ref_id, message_id, title, body) VALUES (?,?,?,?,?)",
        (kind, ref_id, message_id, title or "", body or ""),
    )
    conn.execute(
        "INSERT OR REPLACE INTO search_map(kind, ref_id, row_id) VALUES (?,?,?)", (kind, ref_id, cur.lastrowid)
    )


def log_run(conn: sqlite3.Connection, kind: str, started: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO runs(kind, started_at, finished_at, detail) VALUES (?,?,?,?)",
        (kind, started, now_iso(), detail),
    )
    conn.commit()


def spend_today_usd(conn: sqlite3.Connection, price_in: float, price_out: float, include_batch: bool = False) -> float:
    """Measured spend since midnight UTC. The daily cap ignores batch spend, which you approve
    separately when you run the backfill (batch requests are counted at half price)."""
    since = datetime.now(UTC).strftime("%Y-%m-%dT00:00:00")
    modes = "('sync','ask','draft','batch')" if include_batch else "('sync','ask','draft')"
    total = 0.0
    for r in conn.execute(f"SELECT * FROM usage WHERE at >= ? AND mode IN {modes}", (since,)):
        factor = 0.5 if r["mode"] == "batch" else 1.0
        total += (
            factor
            * (
                (r["input_tokens"] or 0) * price_in
                + (r["output_tokens"] or 0) * price_out
                + (r["cache_read_tokens"] or 0) * price_in * 0.05
                + (r["cache_write_tokens"] or 0) * price_in * 1.25
            )
            / 1e6
        )
    return total
