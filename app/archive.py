"""News archive: every post fetched by "Get news", text and metadata only, for future trend analysis.

Append-only (a trigger forbids deleting), no duplicates: a post is identified by its channel and message id,
so fetching it again only refreshes its text and counters.
"""
from datetime import datetime
from typing import Any, Iterator

from . import db
from .config import settings
from .telegram import Post


def _ts(moment: datetime | None) -> int | None:
    return int(moment.timestamp()) if moment else None


def _source_id(conn, channel: dict[str, Any]) -> int:
    return conn.execute(
        "INSERT INTO archive.sources(tg_id, username, title) VALUES(?, ?, ?) "
        "ON CONFLICT(tg_id) DO UPDATE SET username = excluded.username, title = excluded.title RETURNING id",
        (channel["tg_id"], channel.get("username"), channel["title"]),
    ).fetchone()[0]


def _save_post(conn, post: Post, source_id: int, fetched_at: int, dup_of: int | None) -> int | None:
    text = (post.text_plain or "").strip()
    if not text:
        return None  # media only: nothing to keep
    own = f"{post.channel['tg_id']}/{post.message_id}"
    return conn.execute(
        "INSERT INTO archive.news(source_id, message_id, posted_at, fetched_at, edited_at, views, forwards, "
        "fwd_origin, dup_of, text_z) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(source_id, message_id) DO UPDATE SET text_z = excluded.text_z, "
        "edited_at = excluded.edited_at, views = excluded.views, forwards = excluded.forwards, "
        "dup_of = COALESCE(dup_of, excluded.dup_of) RETURNING id",
        (
            source_id,
            post.message_id,
            _ts(post.posted_at),
            fetched_at,
            _ts(post.edited_at),
            post.views,
            post.forwards,
            post.origin if post.origin and post.origin != own else None,
            dup_of,
            db.pack_text(text),
        ),
    ).fetchone()[0]


def save(groups: list[tuple[Post, list[Post]]]) -> int:
    """Store the posts of a digest (each kept post with its duplicates); returns how many are new."""
    fetched_at = int(datetime.now().timestamp())
    with db.transaction() as conn:
        before = conn.execute("SELECT COUNT(*) FROM archive.news").fetchone()[0]
        sources: dict[int, int] = {}

        def source(post: Post) -> int:
            tg_id = post.channel["tg_id"]
            if tg_id not in sources:
                sources[tg_id] = _source_id(conn, post.channel)
            return sources[tg_id]

        for kept, copies in groups:
            kept_id = _save_post(conn, kept, source(kept), fetched_at, None)
            for copy in copies:
                _save_post(conn, copy, source(copy), fetched_at, kept_id)
        return conn.execute("SELECT COUNT(*) FROM archive.news").fetchone()[0] - before


# ---------- reading, for analysis ----------

def _where(
    since: datetime | None, until: datetime | None, source_id: int | None, text: str | None, unique: bool,
) -> tuple[str, list[Any]]:
    conditions, params = [], []
    if since:
        conditions.append("n.posted_at >= ?")
        params.append(_ts(since))
    if until:
        conditions.append("n.posted_at < ?")
        params.append(_ts(until))
    if source_id:
        conditions.append("n.source_id = ?")
        params.append(source_id)
    if text:
        conditions.append("instr(ulower(news_text(n.text_z)), ?) > 0")
        params.append(text.lower())
    if unique:
        conditions.append("n.dup_of IS NULL")
    return (" WHERE " + " AND ".join(conditions)) if conditions else "", params


def news(
    since: datetime | None = None,
    until: datetime | None = None,
    source_id: int | None = None,
    text: str | None = None,
    unique: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Archived news, newest first. `unique` leaves out copies of the same news from other channels."""
    where, params = _where(since, until, source_id, text, unique)
    return db.query(
        "SELECT n.id, n.posted_at, n.edited_at, n.views, n.forwards, n.fwd_origin, n.dup_of, "
        "s.id AS source_id, s.title AS source, s.username, news_text(n.text_z) AS text, "
        "f.sphere, f.topics, f.sentiment "
        "FROM archive.news n JOIN archive.sources s ON s.id = n.source_id "
        f"LEFT JOIN archive.news_facets f ON f.news_id = n.id{where} "
        "ORDER BY n.posted_at DESC, n.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )


def iter_texts(
    since: datetime | None = None, until: datetime | None = None, unique: bool = True, batch: int = 500,
) -> Iterator[dict[str, Any]]:
    """All news of a period in posting order, in batches: the input of trend analysis."""
    where, params = _where(since, until, None, None, unique)
    last_posted, last_id = -1, 0
    while True:
        rows = db.query(
            "SELECT n.id, n.posted_at, n.views, n.source_id, news_text(n.text_z) AS text "
            f"FROM archive.news n{where}{' AND' if where else ' WHERE'} (n.posted_at, n.id) > (?, ?) "
            "ORDER BY n.posted_at, n.id LIMIT ?",
            (*params, last_posted, last_id, batch),
        )
        yield from rows
        if len(rows) < batch:
            return
        last_posted, last_id = rows[-1]["posted_at"], rows[-1]["id"]


# News are counted per day in buckets of this many seconds: fits every UTC offset (some are :30 or :45).
DAY_BUCKET_SECONDS = 900


def news_days() -> dict[str, int]:
    """Unique news per day of the app's timezone ("YYYY-MM-DD"), for the whole archive."""
    counts: dict[str, int] = {}
    rows = db.query(
        "SELECT posted_at / ? AS bucket, COUNT(*) AS n FROM archive.news WHERE dup_of IS NULL GROUP BY bucket",
        (DAY_BUCKET_SECONDS,),
    )
    for row in rows:
        day = datetime.fromtimestamp(row["bucket"] * DAY_BUCKET_SECONDS, settings.timezone).date().isoformat()
        counts[day] = counts.get(day, 0) + row["n"]
    return counts


def stats() -> dict[str, Any]:
    total = db.query_one(
        "SELECT COUNT(*) AS news, SUM(dup_of IS NULL) AS unique_news, MIN(posted_at) AS first, "
        "MAX(posted_at) AS last, SUM(length(text_z)) AS text_bytes FROM archive.news",
    )
    total["file_bytes"] = (settings.data_dir / db.ARCHIVE_DB).stat().st_size
    total["analyzed"] = db.query_one("SELECT COUNT(*) AS n FROM archive.news_facets")["n"]
    total["sources"] = db.query(
        "SELECT s.id, s.title, s.username, COUNT(n.id) AS news, MAX(n.posted_at) AS last "
        "FROM archive.sources s LEFT JOIN archive.news n ON n.source_id = s.id "
        "GROUP BY s.id ORDER BY news DESC",
    )
    return total
