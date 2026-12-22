"""Learning filter systems end to end: marks, digests, filtering again and the API, with a fake LLM."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app import db, main, taste
from app.db import Decision, DigestStatus, FilterSystem, ItemRestored, Mark, RuleState, SettingKey
from app.digest import DigestRunner
from app.llm import LLMError
from app.rules import Verdict as RuleVerdict
from app.telegram import Post

CHANNEL = {"id": 1, "tg_id": 100, "title": "Город", "username": "city"}
WORDS = ("война", "наука", "спорт")


class FakeTelegram:
    posts: list[Post] = []

    async def authorized_client(self):
        return None

    async def fetch_posts(self, channel, since, until):
        return self.posts

    async def download_media(self, post, directory, url_prefix):
        return []


class FakeLLM:
    """Embeds a text by the topic word in it; rates news by the same word."""

    def __init__(self):
        self.memos, self.rated, self.embedded, self.error = [], [], [], None

    async def current_model(self):
        return "fake"

    async def embed(self, texts):
        if self.error:
            raise self.error
        self.embedded += texts
        vectors = [[float(word in text.lower()) for word in WORDS] for text in texts]
        return [[*vector, float(not any(vector))] for vector in vectors]  # the last one: any other topic

    async def rate_news(self, news, profile, memo="", recent=None):
        if self.error:
            raise self.error
        self.rated.append((memo, recent))
        return {n["id"]: (0.1 if "война" in n["text"] else 0.9, "почему") for n in news}

    async def taste_memo(self, memo, marks):
        self.memos.append(marks)
        return f"− война {len(self.memos)}"

    async def decide(self, text, channel_title, rules, profile):
        return RuleVerdict([rules[0]["id"]] if "война" in text else [], 0, "")


@pytest.fixture(autouse=True)
def database():
    db.connect()
    for table in ("digests", "filters", "taste_marks", "settings"):
        db.execute(f"DELETE FROM {table}")
    yield
    db.close()


def _use(system: str, per_day: int = 5) -> None:
    taste.save_settings(system, per_day)


def _posts(*texts: str) -> list[tuple[Post, list[Post]]]:
    now = datetime.now(timezone.utc)
    return [
        (Post(channel=CHANNEL, messages=[], posted_at=now + timedelta(seconds=i), message_id=i + 1,
              text_plain=text, text_html=text), [])
        for i, text in enumerate(texts)
    ]


def _digest(system: str, hours: float = 24) -> int:
    now = db.now_iso()
    return db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at, system, hours) VALUES(?, ?, ?, ?, ?, ?)",
        (DigestStatus.DONE, now, now, now, system, hours),
    )


def _build(system: str, *texts: str, llm=None, budget: int = 4) -> tuple[int, list[dict]]:
    digest_id = _digest(system)
    runner = DigestRunner(FakeTelegram(), llm or FakeLLM())
    asyncio.run(runner._process_ranked(digest_id, _posts(*texts), system, None, budget, asyncio.Semaphore(1)))
    db.recount_digest(digest_id)
    return digest_id, _items(digest_id)


def _items(digest_id: int) -> list[dict]:
    return db.query("SELECT * FROM digest_items WHERE digest_id = ? ORDER BY id", (digest_id,))


def _marks(system: str) -> dict[int, str]:
    return {r["item_id"]: r["mark"] for r in db.query("SELECT item_id, mark FROM taste_marks WHERE system = ?", (system,))}


def _click(item: dict, mark: str | None) -> None:
    asyncio.run(main.items_mark(item["id"], main.MarkIn(mark=mark)))


def _see(*items: dict) -> None:
    asyncio.run(main.items_seen(main.SeenIn(item_ids=[i["id"] for i in items])))


# ---------- marks ----------

def test_not_interesting_hides_the_news_and_teaches_the_system_that_showed_it():
    digest_id, items = _build(FilterSystem.SIMILAR, "война 1", "наука 1")
    _use(FilterSystem.LEARNED)  # another system is chosen by now
    _click(items[0], Mark.DISLIKED)
    assert _items(digest_id)[0]["decision"] == Decision.HIDE
    assert _marks(FilterSystem.SIMILAR) == {items[0]["id"]: Mark.DISLIKED}
    assert _marks(FilterSystem.LEARNED) == {}
    digest = db.query_one("SELECT shown, hidden FROM digests WHERE id = ?", (digest_id,))
    assert (digest["shown"], digest["hidden"]) == (1, 1)


def test_mark_taken_back_returns_the_news():
    digest_id, items = _build(FilterSystem.SIMILAR, "война 1", "наука 1")
    _see(items[0])
    for item in items:
        _click(item, Mark.DISLIKED)
        _click(item, None)
    assert [i["decision"] for i in _items(digest_id)] == [Decision.SHOW] * 2
    assert _marks(FilterSystem.SIMILAR) == {items[0]["id"]: Mark.SEEN}


def test_seeing_and_opening_do_not_replace_a_button_mark():
    _, items = _build(FilterSystem.SIMILAR, "война 1", "наука 1")
    _click(items[0], Mark.LIKED)
    _see(*items)
    _click(items[0], Mark.OPENED)
    _click(items[1], Mark.OPENED)
    _see(*items)
    assert _marks(FilterSystem.SIMILAR) == {items[0]["id"]: Mark.LIKED, items[1]["id"]: Mark.OPENED}


def test_wrongly_hidden_is_a_mark():
    digest_id, items = _build(FilterSystem.SIMILAR, *[f"наука {i}" for i in range(9)], budget=1)
    hidden = next(i for i in items if i["decision"] == Decision.HIDE)
    asyncio.run(main.items_restore(hidden["id"]))
    assert _marks(FilterSystem.SIMILAR) == {hidden["id"]: Mark.RESTORED}


def test_marks_need_a_learning_system():
    _, items = _build(FilterSystem.SIMILAR, "война 1")
    db.execute("UPDATE digests SET system = ?", (FilterSystem.RULES,))
    with pytest.raises(HTTPException):
        _click(items[0], Mark.DISLIKED)
    db.execute("UPDATE digests SET system = ?", (FilterSystem.SIMILAR,))
    with pytest.raises(HTTPException):
        _click(items[0], Mark.RESTORED)


def test_marks_outlive_digests():
    _, items = _build(FilterSystem.SIMILAR, "война 1")
    _click(items[0], Mark.DISLIKED)
    db.execute("DELETE FROM digests")
    assert len(_marks(FilterSystem.SIMILAR)) == 1


# ---------- scoring ----------

@pytest.mark.parametrize("system", FilterSystem.EMBEDDING)
def test_disliked_topic_goes_down_in_the_next_digest(system):
    _, items = _build(system, "война 1", "война 2", "наука 1", "наука 2")
    for item in items:
        _click(item, Mark.DISLIKED if "война" in item["text_html"] else Mark.LIKED)
    _, later = _build(system, *[f"война {i}" for i in range(3, 9)], *[f"наука {i}" for i in range(3, 6)], budget=3)
    shown = [i["text_html"] for i in later if i["decision"] == Decision.SHOW]
    assert len(shown) == 3 and all("наука" in text for text in shown)
    assert all(i["score"] is not None and i["reason"] for i in later)


def test_vectors_of_marks_are_kept():
    _, items = _build(FilterSystem.SIMILAR, "война 1")
    _click(items[0], Mark.DISLIKED)
    llm = FakeLLM()
    first, _ = asyncio.run(taste.Ranker(llm)._examples(FilterSystem.SIMILAR))
    llm.embedded.clear()
    again, _ = asyncio.run(taste.Ranker(llm)._examples(FilterSystem.SIMILAR))
    assert "война 1" not in llm.embedded  # only the hints are embedded again
    assert again.vectors.shape == first.vectors.shape == (1 + len(taste.COMMON_DISLIKES), len(WORDS) + 1)


def test_about_me_is_the_starting_point():
    db.set_setting(SettingKey.QUESTIONNAIRE, json.dumps({
        "interests": {"options": ["science"], "text": ""}, "dislikes": {"options": ["sport"], "text": "война"},
    }))
    scores = asyncio.run(taste.Ranker(FakeLLM()).score(
        FilterSystem.SIMILAR, [taste.News("a", text) for text in ("наука", "спорт", "война")], None,
    ))
    # The fake model knows Russian words only, the hints are in English except "война".
    assert scores[2].value < 0.5 < scores[0].value + 0.01


def test_editor_updates_its_memo_after_enough_marks():
    llm = FakeLLM()
    _, items = _build(FilterSystem.EDITOR, "война 1", "война 2", "война 3", "наука 1", llm=llm)
    assert llm.memos == [] and llm.rated[0][0] == ""
    for item in items[:3]:
        _click(item, Mark.DISLIKED)
    _build(FilterSystem.EDITOR, "война 4", "наука 2", llm=llm)
    assert len(llm.memos) == 1 and len(llm.memos[0]["disliked"]) == 3
    assert llm.rated[1][0] == "− война 1" and len(llm.rated[1][1]["disliked"]) == 3
    _build(FilterSystem.EDITOR, "наука 3", llm=llm)
    assert len(llm.memos) == 1  # nothing new to learn


def test_editor_failure_on_every_news_fails_the_digest():
    llm = FakeLLM()
    llm.error = LLMError("down")
    with pytest.raises(LLMError):
        _build(FilterSystem.EDITOR, "война 1", llm=llm)


def test_post_without_text_stays_hidden():
    digest_id, items = _build(FilterSystem.SIMILAR, "", "наука 1")
    assert [i["decision"] for i in items] == [Decision.HIDE, Decision.SHOW]
    assert items[0]["score"] is None


def test_startup_does_not_bring_back_news_hidden_by_score():
    digest_id, items = _build(FilterSystem.SIMILAR, *[f"наука {i}" for i in range(9)], budget=1)
    before = [i["decision"] for i in items]
    assert Decision.HIDE in before
    db.show_items_without_rule()
    assert [i["decision"] for i in _items(digest_id)] == before


def test_digest_from_start_to_end_keeps_the_daily_number():
    channel_id = db.execute(
        "INSERT INTO channels(tg_id, title, created_at, fetched_until) VALUES(?, ?, ?, ?)",
        (100, "Город", db.now_iso(), (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()),
    )
    telegram = FakeTelegram()
    telegram.posts = [post for post, _ in _posts(*[f"наука {100 + i}" for i in range(30)])]
    for post in telegram.posts:
        post.channel = {**CHANNEL, "id": channel_id}
    _use(FilterSystem.LEARNED, 20)

    async def run() -> int:
        runner = DigestRunner(telegram, FakeLLM())
        digest_id = await runner.start(None)
        await runner._task
        assert runner.state.snapshot()["processed"] == 30
        return digest_id

    try:
        digest = db.query_one("SELECT * FROM digests WHERE id = ?", (asyncio.run(run()),))
        until = db.query_one("SELECT fetched_until FROM channels WHERE id = ?", (channel_id,))["fetched_until"]
    finally:
        db.execute("DELETE FROM channels")
    assert (digest["status"], digest["system"]) == (DigestStatus.DONE, FilterSystem.LEARNED)
    assert digest["shown"] in (10, 11)  # 20 a day, 12 hours and a moment
    assert digest["shown"] + digest["hidden"] == 30
    assert until == digest["period_to"]


# ---------- filtering again ----------

def _refilter(digest_id: int, llm=None) -> DigestRunner:
    async def run():
        runner = DigestRunner(FakeTelegram(), llm or FakeLLM())
        await runner.refilter(digest_id, [])
        await runner._task
        return runner

    return asyncio.run(run())


def test_switching_the_system_rebuilds_the_unread_feed():
    digest_id, items = _build(FilterSystem.SIMILAR, *[f"война {i}" for i in range(6)], *[f"наука {i}" for i in range(6)])
    read = next(i for i in items if i["decision"] == Decision.SHOW)
    _see(read)
    _use(FilterSystem.EDITOR)
    runner = _refilter(digest_id)
    assert runner.state.status == DigestStatus.DONE and runner.state.reranked
    after = {i["id"]: i for i in _items(digest_id)}
    assert after[read["id"]]["decision"] == Decision.SHOW
    shown = [i for i in after.values() if i["decision"] == Decision.SHOW and i["id"] != read["id"]]
    assert len(shown) == 4  # five a day, one is read already
    assert all("наука" in i["text_html"] for i in shown)
    digest = db.query_one("SELECT * FROM digests WHERE id = ?", (digest_id,))
    assert (digest["system"], digest["shown"], digest["hidden"]) == (FilterSystem.EDITOR, 5, 7)


def test_back_to_rules():
    digest_id, _ = _build(FilterSystem.SIMILAR, "война 1", "наука 1", "наука 2", budget=1)
    db.execute(
        "INSERT INTO filters(source_text, rule, created_at, active) VALUES(?, ?, ?, ?)",
        ("", "Не показывать: войну", db.now_iso(), RuleState.ACTIVE),
    )
    _use(FilterSystem.RULES)
    _refilter(digest_id)
    items = _items(digest_id)
    assert [i["decision"] for i in items] == [Decision.HIDE, Decision.SHOW, Decision.SHOW]
    assert items[0]["rule_id"] is not None and all(i["score"] is None for i in items)


def test_failed_refilter_leaves_the_feed_as_it_was():
    digest_id, before = _build(FilterSystem.SIMILAR, "война 1", "наука 1")
    _use(FilterSystem.EDITOR)
    llm = FakeLLM()
    llm.error = LLMError("down")
    runner = _refilter(digest_id, llm)
    assert runner.state.status == DigestStatus.FAILED
    assert _items(digest_id) == before


def test_marked_and_restored_news_are_left_alone():
    digest_id, items = _build(FilterSystem.SIMILAR, "наука 1", "война 1", "наука 2")
    _click(items[0], Mark.DISLIKED)
    db.execute("UPDATE digest_items SET restored = ? WHERE id = ?", (ItemRestored.YES, items[1]["id"]))
    _use(FilterSystem.EDITOR)
    _refilter(digest_id)
    after = _items(digest_id)
    assert after[0]["decision"] == Decision.HIDE and after[1]["decision"] == Decision.SHOW


# ---------- settings and statistics ----------

def test_settings():
    assert (taste.system(), taste.news_per_day()) == (FilterSystem.DEFAULT, 35)
    _use(FilterSystem.LEARNED, 50)
    assert (taste.system(), taste.news_per_day()) == (FilterSystem.LEARNED, 50)
    for bad in (("5.0", None), (None, 1), (None, 100000)):
        with pytest.raises(ValueError):
            taste.save_settings(*bad)


def test_statistics_of_each_system_and_forgetting():
    _, items = _build(FilterSystem.SIMILAR, "война 1", "наука 1", "наука 2")
    _see(*items)
    _click(items[0], Mark.DISLIKED)
    _, others = _build(FilterSystem.LEARNED, "наука 3")
    _see(*others)
    stats = taste.stats()
    assert (stats[FilterSystem.SIMILAR]["seen"], stats[FilterSystem.SIMILAR]["disliked"]) == (3, 1)
    assert stats[FilterSystem.SIMILAR]["days"][0]["disliked"] == 1
    taste.forget(FilterSystem.SIMILAR)
    stats = taste.stats()
    assert (stats[FilterSystem.SIMILAR]["seen"], stats[FilterSystem.LEARNED]["seen"]) == (0, 1)
