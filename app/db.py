"""SQLite storage. All status/type values come from the constant classes below."""
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from .config import settings
from .i18n import t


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
    PROFILE = "profile"
    FAST_FILTER = "fast_filter"  # compact filtering prompt: FastFilter.ON / unset
    OUTAGE_GROUP = "outage_group"    # power outage group set by the user (empty = determined by the AI)
    OUTAGE_REPORT = "outage_report"  # JSON of the last "Analyze" on the Outages page


class FastFilter:
    ON = "1"


class RuleKind:
    MANUAL = "manual"   # written by the user in settings
    TOPIC = "topic"     # "Don't show similar" → this topic
    SOURCE = "source"   # → this channel
    TYPE = "type"       # → this type of news (ads, polls, digests…)

    FROM_ITEM = (TOPIC, SOURCE, TYPE)


class RuleState:
    INACTIVE = 0
    ACTIVE = 1


class Utility:
    """What an outage channel reports on."""
    POWER = "power"
    WATER = "water"
    ALL = (POWER, WATER)


class ItemRestored:
    NO = 0
    YES = 1  # user pressed "Wrongly hidden"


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

CREATE TABLE IF NOT EXISTS outage_channels (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    utility    TEXT NOT NULL,
    tg_id      INTEGER NOT NULL,
    username   TEXT,
    title      TEXT NOT NULL,
    avatar     TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(utility, tg_id)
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
        (DigestStatus.FAILED, t("digest.interrupted"), DigestStatus.RUNNING),
    )


def _add_column(table: str, column: str, ddl: str) -> None:
    columns = {row["name"] for row in query(f"PRAGMA table_info({table})")}
    if column not in columns:
        execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate() -> None:
    _add_column("channels", "fetched_until", "TEXT")
    # Rules ("filters"): kind, source channel, on/off and statistics.
    _add_column("filters", "kind", f"TEXT NOT NULL DEFAULT '{RuleKind.MANUAL}'")
    _add_column("filters", "source_channel", "TEXT")
    _add_column("filters", "active", f"INTEGER NOT NULL DEFAULT {RuleState.ACTIVE}")
    _add_column("filters", "hits", "INTEGER NOT NULL DEFAULT 0")
    _add_column("filters", "false_hides", "INTEGER NOT NULL DEFAULT 0")
    # Which rule hid the item, how personally relevant it is, whether it was restored.
    _add_column("digest_items", "rule_id", "INTEGER REFERENCES filters(id) ON DELETE SET NULL")
    _add_column("digest_items", "personal_relevance", "INTEGER")
    _add_column("digest_items", "restored", f"INTEGER NOT NULL DEFAULT {ItemRestored.NO}")
    # Duplicates removed at load: their count per digest, and where else the kept item was posted.
    _add_column("digests", "duplicates", "INTEGER NOT NULL DEFAULT 0")
    _add_column("digest_items", "also_in", "TEXT")
    # When the item was first visible on the user's screen (NULL = not seen yet).
    _add_column("digest_items", "seen_at", "TEXT")
    # Short LLM summary of the post ("Briefly" button), cached once generated.
    _add_column("digest_items", "summary", "TEXT")
    # Duplicates combined into one news: LLM-written text from all copies and the original posts.
    _add_column("digest_items", "merged_text", "TEXT")
    _add_column("digest_items", "sources", "TEXT")
    # "Most important" block: LLM pick cached per digest for the set of news it was made from (JSON).
    _add_column("digests", "highlights", "TEXT")
    # Items hidden by rules deleted before deleting a rule brought its items back.
    show_items_without_rule()


def show_items_without_rule() -> None:
    """Bring back hidden items whose rule was deleted (rule_id became NULL), keeping digest counters in sync."""
    execute(
        "UPDATE digests SET hidden = hidden - c.n, shown = shown + c.n "
        "FROM (SELECT digest_id, COUNT(*) AS n FROM digest_items WHERE decision = ? AND rule_id IS NULL "
        "GROUP BY digest_id) AS c WHERE digests.id = c.digest_id",
        (Decision.HIDE,),
    )
    execute(
        "UPDATE digest_items SET decision = ?, reason = NULL WHERE decision = ? AND rule_id IS NULL",
        (Decision.SHOW, Decision.HIDE),
    )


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
