"""DigestRunner end to end with a fake LLM: rules, personal relevance and LLM failures."""
import asyncio
import json
import logging
from datetime import datetime, timezone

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
