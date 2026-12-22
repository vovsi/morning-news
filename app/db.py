"""SQLite storage. All status/type values come from the constant classes below."""
import sqlite3
import threading
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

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
    QUESTIONNAIRE = "questionnaire"  # JSON of the "About me" questionnaire answers, see app/profile.py
    FAST_FILTER = "fast_filter"  # compact filtering prompt: FastFilter.ON / unset
    OUTAGE_GROUP = "outage_group"    # power outage group set by the user (empty = determined by the AI)
    OUTAGE_REPORT = "outage_report"  # JSON of the last "Analyze" on the Outages page
    MORNING_LAST_RUN = "morning_last_run"  # local day (YYYY-MM-DD) of the last finished morning run
    MORNING_ENABLED = "morning_enabled"    # morning run on unlock of the Mac: MorningEnabled.ON / unset
    MORNING_FROM = "morning_from"          # morning run not before this local time, HH:MM (unset = MORNING_FROM env)
    MORNING_LANG = "morning_lang"          # UI language the morning run's AI answers in
    MORNING_STEPS = "morning_steps"        # steps of the morning run, comma-separated (unset = morning.Step.DEFAULT)
    MORNING_WEEKLY_PERIOD = "morning_weekly_period"  # period of the morning run's digest: morning.WeeklyPeriod
    FILTER_SYSTEM = "filter_system"        # how the feed is filtered: FilterSystem (unset = FilterSystem.DEFAULT)
    NEWS_PER_DAY = "news_per_day"          # news a day the learning systems show (unset = NEWS_PER_DAY env)
    TASTE_MEMO = "taste_memo"              # JSON of the memo the AI editor (4.0) keeps about the user's taste, see app/taste.py
    MODEL_SCOUT = "model_scout"            # JSON of the last new model check, see app/scout.py
    MODEL_SCOUT_DISMISSED = "model_scout_dismissed"  # JSON list of model ids the user hid from the candidates
    MODEL_SCOUT_RAM_GB = "model_scout_ram_gb"  # memory of the computer LM Studio runs on, GB (unset = MODEL_SCOUT_MAX_GB env)


class FastFilter:
    ON = "1"


class MorningEnabled:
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


class PeerKind:
    """Telegram peer type of a chat source: a supergroup (a "channel" in the API) or an old basic group."""
    CHANNEL = "channel"
    CHAT = "chat"
    ALL = (CHANNEL, CHAT)


class TrendQuery:
    """What a saved report in archive.trend_reports is."""
    WEEKLY = "weekly_shifts"  # digest of a period: the main shifts of the chosen days and their impact on IT


class WatchUnseen:
    NO = 0
    YES = 1  # it has happened, and the user hasn't opened the Watch page since


class ItemRestored:
    NO = 0
    YES = 1  # user pressed "Wrongly hidden"


class ItemExplored:
    NO = 0
    YES = 1  # shown to learn the user's taste, not because it scored high


class FilterSystem:
    """How the feed is filtered. Every system learns only from the marks made in the feeds it has built."""
    RULES = "1.0"    # the user's rules, checked by the AI
    SIMILAR = "2.0"  # closeness in meaning to the marked news
    LEARNED = "3.0"  # a statistical model trained on the marks
    EDITOR = "4.0"   # the AI rates news by a memo of the user's taste

    ALL = (RULES, SIMILAR, LEARNED, EDITOR)
    LEARNING = (SIMILAR, LEARNED, EDITOR)
    EMBEDDING = (SIMILAR, LEARNED)  # need the embedding model
    DEFAULT = RULES


class Mark:
    """What the user did with a news item."""
    DISLIKED = "disliked"  # "Not interesting" (1.0: hidden with "Don't show similar")
    LIKED = "liked"        # "More like this"
    RESTORED = "restored"  # "Wrongly hidden"
    OPENED = "opened"      # opened the post, its sources or a summary
    SEEN = "seen"          # was on the screen and got no mark

    EXPLICIT = (DISLIKED, LIKED, RESTORED)
    POSITIVE = (LIKED, RESTORED, OPENED)
    SHOWN = (DISLIKED, LIKED, OPENED, SEEN)  # marks of the news the system itself put in the feed
    BY_USER = (DISLIKED, LIKED, OPENED)      # what the UI may set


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

-- Group chats of the Talks page: not news sources, they never reach the feed or the archive.
CREATE TABLE IF NOT EXISTS chat_sources (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    peer_kind  TEXT NOT NULL,
    tg_id      INTEGER NOT NULL,
    username   TEXT,
    title      TEXT NOT NULL,
    avatar     TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(peer_kind, tg_id)
);

-- "What people talk about" reports of the chats (JSON), newest kept.
CREATE TABLE IF NOT EXISTS chat_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    period_from TEXT NOT NULL,
    period_to   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    messages    INTEGER NOT NULL DEFAULT 0,
    report      TEXT NOT NULL,
    model       TEXT
);

-- Watch page: what the user waits for, with the last answer (JSON) and the error of the last check.
CREATE TABLE IF NOT EXISTS watch_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    checked_at TEXT,
    result     TEXT,
    error      TEXT
);

-- What the user did with the news, by the filter system that built the feed. Kept when digests are deleted.
CREATE TABLE IF NOT EXISTS taste_marks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    system       TEXT NOT NULL,
    item_id      INTEGER NOT NULL,  -- digest_items.id, which may be gone
    channel      TEXT NOT NULL,
    text         TEXT NOT NULL,
    mark         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    vector       BLOB,              -- float32 embedding of the text, made when first needed
    vector_model TEXT,
    UNIQUE(system, item_id)
);

CREATE INDEX IF NOT EXISTS idx_digest_items_digest ON digest_items(digest_id, posted_at);
"""

# News archive: every post fetched by "Get news", kept forever for trend analysis.
# A separate file (attached as schema "archive"), so resetting the feed never touches it.
# Compact: times are unix seconds, channels are referenced by a small id, text is raw-deflated plain text.
ARCHIVE_DB = "news_archive.db"
ARCHIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS archive.sources (
    id       INTEGER PRIMARY KEY,
    tg_id    INTEGER NOT NULL UNIQUE,
    username TEXT,
    title    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive.news (
    id         INTEGER PRIMARY KEY,
    source_id  INTEGER NOT NULL REFERENCES sources(id),
    message_id INTEGER NOT NULL,
    posted_at  INTEGER NOT NULL,  -- unix seconds, UTC
    fetched_at INTEGER NOT NULL,
    edited_at  INTEGER,
    views      INTEGER,
    forwards   INTEGER,
    fwd_origin TEXT,              -- "<channel tg id>/<message id>" of the original post for forwards
    dup_of     INTEGER REFERENCES news(id),  -- same news posted earlier/fuller by another channel
    text_z     BLOB NOT NULL,     -- news_text(text_z) gives the text back
    UNIQUE(source_id, message_id)
);
CREATE INDEX IF NOT EXISTS archive.idx_news_posted ON news(posted_at);

-- Analysis groundwork, filled later by the AI: what a news is about...
CREATE TABLE IF NOT EXISTS archive.news_facets (
    news_id     INTEGER PRIMARY KEY REFERENCES news(id),
    sphere      TEXT,     -- area: economy, energy, war, tech, ...
    topics      TEXT,     -- JSON list of short topics / named entities
    sentiment   INTEGER,  -- -2 (very negative) .. 2 (very positive)
    model       TEXT,
    analyzed_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS archive.idx_facets_sphere ON news_facets(sphere);

-- ...and saved trend / forecast reports.
CREATE TABLE IF NOT EXISTS archive.trend_reports (
    id          INTEGER PRIMARY KEY,
    sphere      TEXT,
    query       TEXT,
    period_from INTEGER NOT NULL,
    period_to   INTEGER NOT NULL,
    news_count  INTEGER NOT NULL,
    report      TEXT NOT NULL,
    model       TEXT,
    created_at  INTEGER NOT NULL
);

-- The archive is append-only: nothing in the app can delete news or their sources.
CREATE TRIGGER IF NOT EXISTS archive.news_no_delete BEFORE DELETE ON news
BEGIN SELECT RAISE(ABORT, 'news archive is append-only'); END;
CREATE TRIGGER IF NOT EXISTS archive.sources_no_delete BEFORE DELETE ON sources
BEGIN SELECT RAISE(ABORT, 'news archive is append-only'); END;
"""


def pack_text(text: str) -> bytes:
    """Raw deflate (no zlib header): about half the size of UTF-8 news text."""
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    return compressor.compress(text.encode()) + compressor.flush()


def unpack_text(blob: bytes | None) -> str | None:
    return None if blob is None else zlib.decompress(blob, -15).decode()


def _lower(text: str | None) -> str | None:
    """Unicode lower() for SQL (built-in lower() handles ASCII only)."""
    return None if text is None else text.lower()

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
    _conn.execute("ATTACH DATABASE ? AS archive", (str(settings.data_dir / ARCHIVE_DB),))
    _conn.execute("PRAGMA archive.journal_mode = WAL")
    _conn.executescript(ARCHIVE_SCHEMA)
    _conn.create_function("news_text", 1, unpack_text, deterministic=True)
    _conn.create_function("ulower", 1, _lower, deterministic=True)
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
    # LLM translation of the post ("Translate" button) and the UI language it was made in, cached.
    _add_column("digest_items", "translation", "TEXT")
    _add_column("digest_items", "translation_lang", "TEXT")
    # Duplicates combined into one news: LLM-written text from all copies and the original posts.
    _add_column("digest_items", "merged_text", "TEXT")
    _add_column("digest_items", "sources", "TEXT")
    # "Most important" block: LLM pick cached per digest for the set of news it was made from (JSON).
    _add_column("digests", "highlights", "TEXT")
    # Learning filter systems: which one built the feed, the length of its period (mean of the channels, hours),
    # how interesting each news is (0..1, NULL = not scored) and whether it is there to learn the user's taste.
    _add_column("digests", "system", f"TEXT NOT NULL DEFAULT '{FilterSystem.RULES}'")
    _add_column("digests", "hours", "REAL")
    _add_column("digest_items", "score", "REAL")
    _add_column("digest_items", "explored", f"INTEGER NOT NULL DEFAULT {ItemExplored.NO}")
    # Red counter on the Watch tab.
    _add_column("watch_items", "unseen", f"INTEGER NOT NULL DEFAULT {WatchUnseen.NO}")
    # Items hidden by rules deleted before deleting a rule brought its items back.
    show_items_without_rule()


# Posts with no text and news hidden by their score (learning systems) are hidden by no rule: they stay hidden.
_HIDDEN_BY_RULE = "score IS NULL AND (COALESCE(merged_text, '') <> '' OR COALESCE(text_html, '') <> '')"


def show_items_without_rule() -> None:
    """Bring back hidden items whose rule was deleted (rule_id became NULL), keeping digest counters in sync."""
    execute(
        "UPDATE digests SET hidden = hidden - c.n, shown = shown + c.n "
        "FROM (SELECT digest_id, COUNT(*) AS n FROM digest_items WHERE decision = ? AND rule_id IS NULL "
        f"AND {_HIDDEN_BY_RULE} GROUP BY digest_id) AS c WHERE digests.id = c.digest_id",
        (Decision.HIDE,),
    )
    execute(
        f"UPDATE digest_items SET decision = ?, reason = NULL WHERE decision = ? AND rule_id IS NULL AND {_HIDDEN_BY_RULE}",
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


def recount_digest(digest_id: int) -> None:
    """Counters of a digest from its items."""
    execute(
        "UPDATE digests SET shown = c.shown, hidden = c.hidden FROM ("
        "SELECT COALESCE(SUM(decision = ?), 0) AS shown, COALESCE(SUM(decision = ?), 0) AS hidden "
        "FROM digest_items WHERE digest_id = ?) AS c WHERE id = ?",
        (Decision.SHOW, Decision.HIDE, digest_id, digest_id),
    )


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Several statements committed together (or rolled back on error)."""
    with _lock, _conn:
        yield _conn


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
