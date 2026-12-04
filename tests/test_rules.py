"""Hiding logic: rule matching vs personal relevance, and LLM verdict parsing."""
import pytest

from app.config import settings
from app.db import Decision
from app.rules import (
    UNFOUNDED_RELEVANCE_MAX, Verdict, VerdictError, ground_relevance, mention_in_text, parse_verdict, resolve_decision,
)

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


# ---------- grounding the relevance in the post text ----------

SCHEDULE = "ГРАФІК ДТЕК ВІДКЛЮЧЕНЬ ДЛЯ ДНІПРОПЕТРОВЩИНИ\n1.1 — Світла немає: 10:00–16:30"
MY_STREET = "Завтра не буде води на проспекті Шевченка, будинки 50-70."
OTHER_STREET = "Завтра не буде води на вулиці Яворницького, будинки 10-20."
PROFILE = "живу в городе N, проспект Шевченко 1"


def _verdict(mention: str, relevance: int = 10) -> Verdict:
    return Verdict(matched_rule_ids=[RULE_FIRES], personal_relevance=relevance, user_mention=mention)


def test_quote_from_the_post_keeps_relevance():
    v = ground_relevance(_verdict("проспекті Шевченка"), MY_STREET, PROFILE)
    assert v.personal_relevance == 10


def test_quote_in_other_language_or_case_still_matches():
    assert mention_in_text("проспект Шевченко", MY_STREET)
    assert mention_in_text("ДНЕПР", "Дніпро, лівобережна частина: перепади напруги")


@pytest.mark.parametrize("mention, text", [
    ("проспект Шевченко", SCHEDULE),      # invented: not in the post
    ("проспект Шевченко", OTHER_STREET),  # the user's street put into news about another street
    ("", SCHEDULE),                           # no quote
    ("вулиці Яворницького", OTHER_STREET),    # quoted from the post, but not the user's street
    ("проспекті", MY_STREET),                 # only a generic address word in common with the profile
])
def test_unfounded_relevance_is_capped(mention, text):
    v = ground_relevance(_verdict(mention), text, PROFILE)
    assert v.personal_relevance == UNFOUNDED_RELEVANCE_MAX
    assert resolve_decision(v.matched_rule_ids, v.personal_relevance, ACTIVE, THRESHOLD).decision == Decision.HIDE


def test_low_relevance_is_left_alone():
    v = ground_relevance(_verdict("", relevance=2), SCHEDULE, PROFILE)
    assert v.personal_relevance == 2


def test_parse_reads_user_mention():
    v = parse_verdict('{"matched_rule_ids": [], "personal_relevance": 9, "user_mention": " вул. Січова "}')
    assert v.user_mention == "вул. Січова"


def test_without_profile_relevance_is_capped():
    v = ground_relevance(_verdict("проспекті Шевченка"), MY_STREET, None)
    assert v.personal_relevance == UNFOUNDED_RELEVANCE_MAX
