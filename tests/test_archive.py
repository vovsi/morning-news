"""News archive: no duplicates on refetch, text only, deleting is impossible."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app import archive, db
from app.telegram import Post

CHANNEL_A = {"id": 1, "tg_id": 1001, "username": "news_a", "title": "News A"}
CHANNEL_B = {"id": 2, "tg_id": 1002, "username": None, "title": "News B"}
NOW = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)


def post(channel: dict, message_id: int, text: str, minutes: int = 0, views: int | None = None) -> Post:
    return Post(
        channel=channel,
        messages=[],
        posted_at=NOW + timedelta(minutes=minutes),
        message_id=message_id,
        text_plain=text,
        text_html=f"<b>{text}</b>",
        origin=f"{channel['tg_id']}/{message_id}",
        views=views,
    )


@pytest.fixture(autouse=True)
def database():
    db.connect()
    yield
    db.close()


def count() -> int:
    return db.query_one("SELECT COUNT(*) AS n FROM archive.news")["n"]


def test_refetch_makes_no_duplicates_and_refreshes_counters():
    start = count()
    kept = post(CHANNEL_A, 10, "Курс гривні зріс до 41.2", views=100)
    copy = post(CHANNEL_B, 20, "Курс гривны вырос до 41.2", minutes=5)
    assert archive.save([(kept, [copy])]) == 2

    kept.views = 250
    assert archive.save([(kept, [copy])]) == 0
    assert count() == start + 2

    rows = archive.news(text="ГРИВН", limit=10)
    by_source = {row["source"]: row for row in rows}
    assert by_source["News A"]["views"] == 250
    assert by_source["News A"]["text"] == "Курс гривні зріс до 41.2"  # plain text, no html
    assert by_source["News B"]["dup_of"] == by_source["News A"]["id"]
    assert [r["source"] for r in archive.news(text="ГРИВН", unique=True)] == ["News A"]


def test_media_only_posts_are_skipped():
    assert archive.save([(post(CHANNEL_A, 30, "  "), [])]) == 0


def test_text_is_stored_compressed():
    text = "Новини енергетики. " * 50
    archive.save([(post(CHANNEL_A, 40, text), [])])
    row = db.query_one(
        "SELECT length(text_z) AS size, news_text(text_z) AS text FROM archive.news WHERE message_id = ?", (40,),
    )
    assert row["text"] == text.strip()
    assert row["size"] < len(text.encode()) / 4


def test_news_and_sources_cannot_be_deleted():
    archive.save([(post(CHANNEL_A, 50, "Something happened"), [])])
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM archive.news")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM archive.sources")
    assert count() > 0


def test_reset_of_the_feed_keeps_the_archive():
    archive.save([(post(CHANNEL_A, 60, "Kept forever"), [])])
    before = count()
    db.execute("DELETE FROM digests")
    assert count() == before


def test_iter_texts_reads_a_period_in_order_in_batches():
    archive.save([(post(CHANNEL_B, 100 + i, f"Batch news {i}", minutes=600 + i), []) for i in range(7)])
    texts = [
        row["text"] for row in archive.iter_texts(NOW + timedelta(minutes=600), NOW + timedelta(minutes=700), batch=3)
    ]
    assert texts == [f"Batch news {i}" for i in range(7)]


def test_stats():
    archive.save([(post(CHANNEL_A, 70, "Stats news"), [])])
    stats = archive.stats()
    assert stats["news"] == count()
    assert stats["file_bytes"] > 0
    assert any(source["title"] == "News A" for source in stats["sources"])
