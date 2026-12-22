"""Counter of unread news on the Feed tab."""
import pytest

from app import db
from app.db import Decision, DigestStatus
from app.main import unseen_news


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    yield
    db.execute("DELETE FROM digests")
    db.close()


def digest(status, items):
    now = db.now_iso()
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)", (status, now, now, now))
    for n, (decision, seen_at) in enumerate(items):
        db.execute(
            "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, decision, seen_at) VALUES(?, ?, ?, ?, ?, ?)",
            (digest_id, "c", n, now, decision, seen_at))


def test_only_shown_and_unseen_news_of_the_last_finished_digest_count():
    assert unseen_news() == 0
    digest(DigestStatus.DONE, [(Decision.SHOW, None)] * 5)
    digest(DigestStatus.DONE, [(Decision.SHOW, None), (Decision.SHOW, None), (Decision.SHOW, "2026"), (Decision.HIDE, None)])
    digest(DigestStatus.RUNNING, [(Decision.SHOW, None)] * 3)
    assert unseen_news() == 2
