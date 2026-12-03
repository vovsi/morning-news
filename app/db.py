"""SQLite storage. All status/type values come from the constant classes below."""
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from .config import settings


class DigestStatus:
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Decision:
    SHOW = "show"
    HIDE = "hide"


class ChannelState:
    DISABLED = 0
    ENABLED = 1


class SettingKey:
    LLM_MODEL = "llm_model"


SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id      INTEGER NOT NULL UNIQUE,
    username   TEXT,
    title      TEXT NOT NULL,
    avatar     TEXT,
    enabled    INTEGER NOT NULL DEFAULT 1,
    fetched_until TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS filters (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_text TEXT NOT NULL,
    rule        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS digests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    status      TEXT NOT NULL,
    period_from TEXT NOT NULL,
    period_to   TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    total       INTEGER NOT NULL DEFAULT 0,
    shown       INTEGER NOT NULL DEFAULT 0,
    hidden      INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS digest_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_id        INTEGER NOT NULL REFERENCES digests(id) ON DELETE CASCADE,
    channel_title    TEXT NOT NULL,
    channel_username TEXT,
    channel_avatar   TEXT,
    message_id       INTEGER NOT NULL,
    posted_at        TEXT NOT NULL,
    text_html        TEXT,
    link             TEXT,
    media            TEXT,
    decision         TEXT NOT NULL,
    reason           TEXT
);

CREATE INDEX IF NOT EXISTS idx_digest_items_digest ON digest_items(digest_id, posted_at);
"""

_conn: sqlite3.Connection | None = None
_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> None:
    global _conn
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(settings.data_dir / "morning_news.db", check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA foreign_keys = ON")
    _conn.execute("PRAGMA journal_mode = WAL")
    _conn.executescript(SCHEMA)
    _migrate()
    # A digest left "running" means the container was stopped mid-run.
    execute(
        "UPDATE digests SET status = ?, error = ? WHERE status = ?",
        (DigestStatus.FAILED, "Прервано перезапуском приложения", DigestStatus.RUNNING),
    )


def _migrate() -> None:
    columns = {row["name"] for row in query("PRAGMA table_info(channels)")}
    if "fetched_until" not in columns:
        execute("ALTER TABLE channels ADD COLUMN fetched_until TEXT")


def close() -> None:
    if _conn is not None:
        _conn.close()


def query(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def query_one(sql: str, params: tuple = ()) -> dict[str, Any] | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()) -> int:
    with _lock:
        cur = _conn.execute(sql, params)
        _conn.commit()
        return cur.lastrowid


def get_setting(key: str) -> str | None:
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else None


def set_setting(key: str, value: str | None) -> None:
    if value:
        execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    else:
        execute("DELETE FROM settings WHERE key = ?", (key,))
