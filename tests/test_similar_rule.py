""""Don't show similar": extending an existing rule on the same topic instead of adding a new one."""
import asyncio
import json

import pytest

from app import db, main
from app.db import Decision, DigestStatus, RuleKind, RuleState
from app.llm import LLMService
from app.rules import Verdict


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    db.execute("DELETE FROM filters")
    yield
    db.close()


def _similar(answer: dict, rules: list[dict]):
    service = LLMService()

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return json.dumps(answer, ensure_ascii=False)

    service.chat = fake_chat
    try:
        return asyncio.run(service.similar_rule("Не показывать: опросы", rules))
    finally:
        asyncio.run(service.close())


RULES = [{"id": 7, "rule": "Не показывать: рекламу"}, {"id": 8, "rule": "Не показывать: мемы"}]


def test_similar_rule_found():
    assert _similar({"rule_id": 7, "rule": "«Не показывать: рекламу, опросы»"}, RULES) == (7, "Не показывать: рекламу, опросы")


@pytest.mark.parametrize("answer", [
    {"rule_id": 0, "rule": ""},
    {"rule_id": 99, "rule": "Не показывать: что-то"},  # unknown id
    {"rule_id": 7, "rule": " "},
])
def test_similar_rule_none(answer):
    assert _similar(answer, RULES) is None


def test_extend_and_undo_restore_rule_and_item(monkeypatch):
    async def fake_decide(text, channel_title, rules, profile):
        return Verdict(matched_rule_ids=[rule["id"] for rule in rules])

    monkeypatch.setattr(main.llm, "decide", fake_decide)
    rule_id = db.execute(
        "INSERT INTO filters(source_text, rule, created_at, kind, active, hits) VALUES(?, ?, ?, ?, ?, ?)",
        ("src", "Не показывать: рекламу", db.now_iso(), RuleKind.TYPE, RuleState.ACTIVE, 2),
    )
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at, shown, hidden) VALUES(?, ?, ?, ?, ?, ?)",
        (DigestStatus.DONE, db.now_iso(), db.now_iso(), db.now_iso(), 1, 0),
    )
    item_id = db.execute(
        "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, decision) VALUES(?, ?, ?, ?, ?)",
        (digest_id, "Канал", 1, db.now_iso(), Decision.SHOW),
    )
    body = main.RuleFromItemIn(item_id=item_id, kind=RuleKind.TYPE, text="Не показывать: рекламу, опросы",
                               extend_rule_id=rule_id)
    r = asyncio.run(main.filters_from_item(body))
    assert r["previous_rule"] == "Не показывать: рекламу"
    assert db.query_one("SELECT COUNT(*) AS n FROM filters")["n"] == 1
    rule = db.query_one("SELECT rule, hits FROM filters WHERE id = ?", (rule_id,))
    assert rule == {"rule": "Не показывать: рекламу, опросы", "hits": 3}
    item = db.query_one("SELECT decision, rule_id FROM digest_items WHERE id = ?", (item_id,))
    assert item == {"decision": Decision.HIDE, "rule_id": rule_id}

    asyncio.run(main.filters_undo(rule_id, main.UndoRuleIn(item_id=item_id, previous_rule=r["previous_rule"])))
    rule = db.query_one("SELECT rule, hits FROM filters WHERE id = ?", (rule_id,))
    assert rule == {"rule": "Не показывать: рекламу", "hits": 2}
    item = db.query_one("SELECT decision FROM digest_items WHERE id = ?", (item_id,))
    assert item["decision"] == Decision.SHOW
