"""Merging overlapping rules: cleaning the LLM answer and replacing rules in the database."""
import asyncio
import json

import pytest

from app import db, main
from app.db import Decision, DigestStatus, RuleKind, RuleState
from app.llm import LLMService


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    db.execute("DELETE FROM filters")
    yield
    db.close()


def _rule(text: str, kind: str = RuleKind.TOPIC, hits: int = 0, false_hides: int = 0) -> int:
    return db.execute(
        "INSERT INTO filters(source_text, rule, created_at, kind, active, hits, false_hides) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (text, text, db.now_iso(), kind, RuleState.ACTIVE, hits, false_hides),
    )


def test_merge_rules_drops_unknown_repeated_and_single_ids():
    service = LLMService()
    answer = {"groups": [
        {"rule_ids": [1, 2, 99], "rule": "«Не показывать: А и Б»"},
        {"rule_ids": [2, 3], "rule": "Не показывать: Б и В"},  # 2 is taken: only 3 is left
        {"rule_ids": [4, 5], "rule": " "},
    ]}

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return json.dumps(answer, ensure_ascii=False)

    service.chat = fake_chat
    rules = [{"id": i, "rule": f"r{i}"} for i in range(1, 6)]
    groups = asyncio.run(service.merge_rules(rules))
    asyncio.run(service.close())
    assert groups == [{"rule_ids": [1, 2], "rule": "Не показывать: А и Б", "note": ""}]


def test_merge_apply_replaces_rules_and_moves_items():
    a = _rule("Не показывать: ДТП", hits=3, false_hides=1)
    b = _rule("Не показывать: пожары", hits=2)
    c = _rule("Не показывать: рекламу", kind=RuleKind.TYPE)
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)",
        (DigestStatus.DONE, db.now_iso(), db.now_iso(), db.now_iso()),
    )
    item_id = db.execute(
        "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, decision, reason, rule_id) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (digest_id, "Город", 1, db.now_iso(), Decision.HIDE, "Не показывать: пожары", b),
    )

    body = main.MergeApplyIn(groups=[main.MergeGroupIn(rule_ids=[a, b], rule="Не показывать: происшествия")])
    result = asyncio.run(main.filters_merge_apply(body))

    new_id = result["created"][0]
    rules = {row["id"]: row for row in db.query("SELECT * FROM filters")}
    assert set(rules) == {c, new_id}
    assert rules[new_id]["hits"] == 5
    assert rules[new_id]["false_hides"] == 1
    assert rules[new_id]["kind"] == RuleKind.TOPIC
    item = db.query_one("SELECT rule_id, reason FROM digest_items WHERE id = ?", (item_id,))
    assert item == {"rule_id": new_id, "reason": "Не показывать: происшествия"}
