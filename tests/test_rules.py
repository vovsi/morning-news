"""Hiding logic: rule matching vs personal relevance, and LLM verdict parsing."""
import pytest

from app.config import settings
from app.db import Decision
from app.rules import VerdictError, parse_verdict, resolve_decision

THRESHOLD = settings.personal_relevance_threshold
RULE_FIRES = 3
RULE_OTHER = 5
ACTIVE = {RULE_FIRES, RULE_OTHER}


def test_matched_rule_hides():
    r = resolve_decision([RULE_FIRES], 0, ACTIVE, THRESHOLD)
    assert r.decision == Decision.HIDE
    assert r.rule_id == RULE_FIRES


def test_no_match_shows():
    r = resolve_decision([], 0, ACTIVE, THRESHOLD)
    assert r.decision == Decision.SHOW
    assert r.rule_id is None


def test_high_personal_relevance_beats_rule():
    r = resolve_decision([RULE_FIRES], THRESHOLD, ACTIVE, THRESHOLD)
    assert r.decision == Decision.SHOW
    assert r.rule_id is None


def test_relevance_just_below_threshold_still_hidden():
    r = resolve_decision([RULE_FIRES], THRESHOLD - 1, ACTIVE, THRESHOLD)
    assert r.decision == Decision.HIDE


def test_unknown_or_inactive_rule_ids_are_ignored():
    r = resolve_decision([999], 0, ACTIVE, THRESHOLD)
    assert r.decision == Decision.SHOW


def test_first_valid_rule_wins():
    r = resolve_decision([999, RULE_OTHER, RULE_FIRES], 0, ACTIVE, THRESHOLD)
    assert r.rule_id == RULE_OTHER


def test_parse_valid_verdict_with_noise():
    raw = 'Ответ:\n```json\n{"matched_rule_ids": [3, 3], "personal_relevance": 12, "reason": "пожар"}\n```'
    v = parse_verdict(raw)
    assert v.matched_rule_ids == [3]
    assert v.personal_relevance == 10  # clamped
    assert v.reason == "пожар"


@pytest.mark.parametrize("raw", [
    "",
    "show",
    "{не json}",
    '{"matched_rule_ids": "3", "personal_relevance": 0}',
    '{"matched_rule_ids": [true], "personal_relevance": 0}',
    '{"matched_rule_ids": [3]}',
    '{"matched_rule_ids": [3], "personal_relevance": "высокая"}',
    '[1, 2]',
])
def test_parse_rejects_malformed(raw):
    with pytest.raises(VerdictError):
        parse_verdict(raw)
