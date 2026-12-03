"""DigestRunner end to end with a fake LLM: rules, personal relevance and LLM failures."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.config import settings
from app.db import Decision, DigestStatus, RuleKind, RuleState
from app.digest import DigestRunner
from app.i18n import t
from app.llm import LLMError
from app.rules import VerdictError, parse_verdict
from app.telegram import Post

CHANNEL = {"id": 1, "tg_id": 100, "title": "Город", "username": "city"}


class FakeTelegram:
    async def download_media(self, post, directory, url_prefix):
        return []


class FakeLLM:
    def __init__(self, answer: str | Exception):
        self.answer = answer

    async def decide(self, text, channel_title, rules, profile):
        if isinstance(self.answer, Exception):
            raise self.answer
        try:
            return parse_verdict(self.answer)
        except VerdictError as e:
            raise LLMError(str(e)) from e


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    db.execute("DELETE FROM filters")
    yield
    db.close()


def _rule() -> int:
    return db.execute(
        "INSERT INTO filters(source_text, rule, created_at, kind, active) VALUES(?, ?, ?, ?, ?)",
        ("тест", "Не показывать: происшествия вне моего района", db.now_iso(), RuleKind.TOPIC, RuleState.ACTIVE),
    )


def _digest() -> int:
    now = db.now_iso()
    return db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)",
        (DigestStatus.RUNNING, now, now, now),
    )


def _post() -> Post:
    return Post(
        channel=CHANNEL, messages=[], posted_at=datetime.now(timezone.utc), message_id=1,
        text_plain="Пожар на улице Героев Днепра", text_html="Пожар на улице Героев Днепра",
    )


def _run(answer) -> dict:
    runner = DigestRunner(FakeTelegram(), FakeLLM(answer))
    digest_id = _digest()
    rules = db.query("SELECT id, rule FROM filters WHERE active = ?", (RuleState.ACTIVE,))
    asyncio.run(runner._process(digest_id, _post(), rules, profile="живу на Оболони"))
    item = db.query_one("SELECT * FROM digest_items WHERE digest_id = ?", (digest_id,))
    item["errors"] = runner.state.errors
    return item


def test_rule_hides_item_and_counts_hit():
    rule_id = _rule()
    item = _run(json.dumps({"matched_rule_ids": [rule_id], "personal_relevance": 2, "reason": "пожар"}))
    assert item["decision"] == Decision.HIDE
    assert item["rule_id"] == rule_id
    assert item["reason"].startswith("Не показывать")
    assert db.query_one("SELECT hits FROM filters WHERE id = ?", (rule_id,))["hits"] == 1


def test_personally_relevant_item_is_shown_despite_rule():
    rule_id = _rule()
    answer = {"matched_rule_ids": [rule_id], "personal_relevance": settings.personal_relevance_threshold, "reason": "его улица"}
    item = _run(json.dumps(answer))
    assert item["decision"] == Decision.SHOW
    assert item["rule_id"] is None
    assert item["personal_relevance"] == settings.personal_relevance_threshold
    assert db.query_one("SELECT hits FROM filters WHERE id = ?", (rule_id,))["hits"] == 0


@pytest.mark.parametrize("answer", [LLMError("LM Studio недоступна"), "какой-то мусор без JSON"])
def test_llm_failure_shows_item_and_logs(answer, caplog):
    _rule()
    with caplog.at_level(logging.WARNING, logger="morning-news.digest"):
        item = _run(answer)
    assert item["decision"] == Decision.SHOW
    assert item["errors"] == 1
    assert item["reason"].startswith(t("digest.llm_error", error=""))
    assert any("shown unfiltered" in r.message for r in caplog.records)


class DedupLLM:
    """Says every borderline pair is the same news, or fails like an unavailable LM Studio."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

    async def same_news(self, first, first_channel, second, second_channel):
        self.calls += 1
        if self.fail:
            raise LLMError("LM Studio is unavailable")
        return True

    async def combine_news(self, posts):
        self.calls += 1
        if self.fail:
            raise LLMError("LM Studio is unavailable")
        self.combined = posts
        return "Беларусь готова пропускать украинское зерно транзитом.\n• Источник: МИД, Reuters"


OTHER = {"id": 2, "tg_id": 200, "title": "Другой канал", "username": "other"}


def _posts() -> list[Post]:
    now = datetime.now(timezone.utc)
    texts = [
        (CHANNEL, "Беларусь готова осуществлять транзит украинского зерна через свою территорию, - МИД Варанков."),
        (OTHER, "Білорусь готова здійснювати транзит українського зерна через свою територію, – МЗС Варанков. Reuters"),
        (OTHER, "У Києві та області запровадили екстрені відключення електроенергії, - Укренерго."),
    ]
    return [
        Post(channel=ch, messages=[], posted_at=now + timedelta(minutes=i), message_id=i + 1,
             text_plain=text, text_html=text, link=f"https://t.me/{ch['username']}/{i + 1}", origin=f"{ch['tg_id']}/{i + 1}")
        for i, (ch, text) in enumerate(texts)
    ]


def test_dedup_keeps_earliest_post_and_remembers_copies():
    llm = DedupLLM()
    runner = DigestRunner(FakeTelegram(), llm)
    unique = asyncio.run(runner._dedup(_posts()))
    # The fuller Ukrainian version is kept, the shorter copy goes to "also in".
    assert [(post.message_id, [c.message_id for c in copies]) for post, copies in unique] == [(2, [1]), (3, [])]
    assert runner.state.duplicates == 1
    assert llm.calls == 1

    digest_id = _digest()
    post, copies = unique[0]
    asyncio.run(runner._process(digest_id, post, [], None, copies))
    item = db.query_one("SELECT * FROM digest_items WHERE digest_id = ?", (digest_id,))
    assert json.loads(item["also_in"]) == [
        {"channel": "Город", "username": "city", "link": "https://t.me/city/1"},
    ]
    # Copies are combined into one text, in posting order; the originals are kept for the "Sources" window.
    assert [channel for _, channel in llm.combined] == ["Город", "Другой канал"]
    assert item["merged_text"].startswith("Беларусь готова")
    sources = json.loads(item["sources"])
    assert [(src["channel"], src["link"]) for src in sources] == [
        ("Город", "https://t.me/city/1"), ("Другой канал", "https://t.me/other/2"),
    ]
    assert sources[0]["text_html"].startswith("Беларусь")


def test_combined_text_is_filtered():
    rule_id = _rule()
    seen = []

    class CombineAndDecide(DedupLLM):
        async def decide(self, text, channel_title, rules, profile):
            seen.append(text)
            return parse_verdict(json.dumps({"matched_rule_ids": [rule_id], "personal_relevance": 0, "reason": ""}))

    runner = DigestRunner(FakeTelegram(), CombineAndDecide())
    posts = _posts()
    digest_id = _digest()
    rules = db.query("SELECT id, rule FROM filters WHERE active = ?", (RuleState.ACTIVE,))
    asyncio.run(runner._process(digest_id, posts[1], rules, None, [posts[0]]))
    item = db.query_one("SELECT * FROM digest_items WHERE digest_id = ?", (digest_id,))
    assert seen == [item["merged_text"]]
    assert item["decision"] == Decision.HIDE


def test_combine_failure_keeps_fullest_post():
    llm = DedupLLM(fail=True)
    runner = DigestRunner(FakeTelegram(), llm)
    posts = _posts()
    digest_id = _digest()
    asyncio.run(runner._process(digest_id, posts[1], [], None, [posts[0]]))
    asyncio.run(runner._process(digest_id, posts[2], [], None, [posts[0]]))
    items = db.query("SELECT * FROM digest_items WHERE digest_id = ? ORDER BY id", (digest_id,))
    assert [item["merged_text"] for item in items] == [None, None]
    assert all(len(json.loads(item["sources"])) == 2 for item in items)
    assert llm.calls == 1  # gives up after the first failure


def test_dedup_without_llm_keeps_borderline_posts():
    llm = DedupLLM(fail=True)
    runner = DigestRunner(FakeTelegram(), llm)
    unique = asyncio.run(runner._dedup(_posts()))
    assert len(unique) == 3
    assert runner.state.duplicates == 0
    assert llm.calls == 1  # gives up after the first failure
