""""Don't show similar": why an item got into the feed, checking the fix on it, undo."""
import asyncio

import pytest

from app import db, feedback, main, profile
from app.db import Decision, DigestStatus, RuleKind, RuleState
from app.rules import Verdict

RULES = [{"id": 1, "rule": "Не показывать: графики отключений"}, {"id": 2, "rule": "Не показывать: рекламу"}]


@pytest.mark.parametrize("verdict, cause, rule_id", [
    (Verdict(matched_rule_ids=[1], personal_relevance=0), feedback.Cause.CAUGHT, 1),
    (Verdict(matched_rule_ids=[1], personal_relevance=10), feedback.Cause.RELEVANCE, 1),
    (Verdict(matched_rule_ids=[], personal_relevance=0), feedback.Cause.MISSED, None),
    (Verdict(matched_rule_ids=[99], personal_relevance=0), feedback.Cause.MISSED, None),  # invented id
])
def test_diagnose(verdict, cause, rule_id):
    d = feedback.diagnose(verdict, RULES)
    assert (d.cause, d.rule_id) == (cause, rule_id)
    assert d.rule_ids == ((rule_id,) if rule_id else ())


def test_hides_by_a_given_rule_only():
    verdict = Verdict(matched_rule_ids=[2], personal_relevance=0)
    assert feedback.hides(verdict, RULES)
    assert not feedback.hides(verdict, RULES, rule_id=1)


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    db.execute("DELETE FROM filters")
    profile.save_answers({"city": {"text": "город N"}, "dislikes": {"text": "гороскопы"}})
    yield
    db.close()


def _rule(text: str) -> int:
    return db.execute(
        "INSERT INTO filters(source_text, rule, created_at, kind, active, hits) VALUES(?, ?, ?, ?, ?, ?)",
        ("src", text, db.now_iso(), RuleKind.TOPIC, RuleState.ACTIVE, 0),
    )


def _item(text: str = "Графік відключень по групах") -> int:
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at, shown, hidden) VALUES(?, ?, ?, ?, ?, ?)",
        (DigestStatus.DONE, db.now_iso(), db.now_iso(), db.now_iso(), 1, 0),
    )
    return db.execute(
        "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, text_html, decision) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (digest_id, "Канал", 1, db.now_iso(), text, Decision.SHOW),
    )


def _fake_llm(monkeypatch, decide, refined: str = "Не показывать: графики отключений (по группам)"):
    calls = {"decide": 0, "refine": 0}

    async def fake_decide(text, channel_title, rules, profile):
        calls["decide"] += 1
        return decide(rules, profile)

    async def fake_refine(rule, text, channel_title):
        calls["refine"] += 1
        return refined

    monkeypatch.setattr(main.llm, "decide", fake_decide)
    monkeypatch.setattr(main.llm, "refine_rule", fake_refine)
    return calls


def test_new_rule_caught_at_once_is_not_refined(monkeypatch):
    calls = _fake_llm(monkeypatch, lambda rules, profile: Verdict(matched_rule_ids=[r["id"] for r in rules]))
    item_id = _item()
    body = main.RuleFromItemIn(item_id=item_id, kind=RuleKind.TOPIC, text="Не показывать: графики отключений")
    r = asyncio.run(main.filters_from_item(body))
    assert (r["caught"], r["refined"]) == (True, False)
    assert calls == {"decide": 1, "refine": 0}


def test_rule_that_misses_its_item_is_refined_once(monkeypatch):
    # The rule catches the item only once it is refined.
    def decide(rules, profile):
        return Verdict(matched_rule_ids=[r["id"] for r in rules if "по группам" in r["rule"]])

    calls = _fake_llm(monkeypatch, decide)
    item_id = _item()
    body = main.RuleFromItemIn(item_id=item_id, kind=RuleKind.TOPIC, text="Не показывать: графики отключений")
    r = asyncio.run(main.filters_from_item(body))
    assert (r["caught"], r["refined"]) == (True, True)
    assert r["rule"]["rule"] == "Не показывать: графики отключений (по группам)"
    item = db.query_one("SELECT decision, reason FROM digest_items WHERE id = ?", (item_id,))
    assert item == {"decision": Decision.HIDE, "reason": r["rule"]["rule"]}
    assert calls == {"decide": 2, "refine": 1}


def test_rule_still_missing_is_reported(monkeypatch):
    _fake_llm(monkeypatch, lambda rules, profile: Verdict())
    item_id = _item()
    body = main.RuleFromItemIn(item_id=item_id, kind=RuleKind.TOPIC, text="Не показывать: графики отключений")
    r = asyncio.run(main.filters_from_item(body))
    assert (r["caught"], r["refined"]) == (False, True)
    # The item is hidden anyway: the user asked for it.
    assert db.query_one("SELECT decision FROM digest_items WHERE id = ?", (item_id,))["decision"] == Decision.HIDE


def test_not_relevant_adds_profile_line_and_undo_restores(monkeypatch):
    rule_id = _rule("Не показывать: графики отключений, кроме моего района")
    # Relevance drops once the profile says such news doesn't concern the user.
    _fake_llm(monkeypatch, lambda rules, profile: Verdict(
        matched_rule_ids=[rule_id], personal_relevance=0 if "не касаются" in profile else 10,
    ))
    item_id = _item()
    note = "Меня лично не касаются: графики по группам для всего города"
    r = asyncio.run(main.items_not_relevant(item_id, main.NotRelevantIn(rule_id=rule_id, note=note)))
    assert r["caught"] is True
    assert profile.answers()["dislikes"]["text"] == f"гороскопы\n{note}"
    item = db.query_one("SELECT decision, rule_id FROM digest_items WHERE id = ?", (item_id,))
    assert item == {"decision": Decision.HIDE, "rule_id": rule_id}

    asyncio.run(main.items_unhide(item_id, main.UnhideItemIn(previous_profile=r["previous_profile"])))
    assert profile.answers()["dislikes"]["text"] == "гороскопы"
    assert db.query_one("SELECT decision FROM digest_items WHERE id = ?", (item_id,))["decision"] == Decision.SHOW
    assert db.query_one("SELECT hits FROM filters WHERE id = ?", (rule_id,))["hits"] == 0


def test_hide_by_existing_rule_and_undo():
    rule_id = _rule("Не показывать: графики отключений")
    item_id = _item()
    asyncio.run(main.items_hide(item_id, main.HideItemIn(rule_id=rule_id)))
    assert db.query_one("SELECT decision FROM digest_items WHERE id = ?", (item_id,))["decision"] == Decision.HIDE
    assert db.query_one("SELECT hits FROM filters WHERE id = ?", (rule_id,))["hits"] == 1
    asyncio.run(main.items_unhide(item_id, main.UnhideItemIn()))
    assert db.query_one("SELECT decision FROM digest_items WHERE id = ?", (item_id,))["decision"] == Decision.SHOW
    assert db.query_one("SELECT hits FROM filters WHERE id = ?", (rule_id,))["hits"] == 0


def test_suggest_for_caught_item_offers_hiding_only(monkeypatch):
    rule_id = _rule("Не показывать: графики отключений")
    _fake_llm(monkeypatch, lambda rules, profile: Verdict(matched_rule_ids=[rule_id]))

    async def no_call(*args, **kwargs):
        raise AssertionError("no rule should be drafted for an item the rules already hide")

    monkeypatch.setattr(main.llm, "suggest_rule", no_call)
    r = asyncio.run(main.items_suggest_rule(_item(), main.SuggestRuleIn(kind=RuleKind.TOPIC)))
    assert r["diagnosis"]["cause"] == feedback.Cause.CAUGHT
    assert r["diagnosis"]["rule"]["id"] == rule_id
    assert r["text"] is None
