"""Pure rule logic: parsing the LLM verdict and deciding whether a news item is hidden."""
import json
import re
from dataclasses import dataclass, field, replace

from .db import Decision

JSON_RE = re.compile(r"\{.*\}", re.S)

RELEVANCE_MIN = 0
RELEVANCE_MAX = 10
# Highest relevance a verdict keeps when the user's place is not actually named in the post.
UNFOUNDED_RELEVANCE_MAX = 3

WORD_RE = re.compile(r"[^\W\d_]+")
MENTION_MIN_WORD = 4  # shorter words ("на", "вул") are not checked
MENTION_STEM = 5      # words match by their beginning: endings differ between cases and languages
# Ukrainian and Russian spell the same names with different i/e letters (Дніпро / Днепр).
_FOLD = str.maketrans("іїиыєё", "ееееее")
# Address words shared by any two addresses: a match on them alone says nothing.
GENERIC_PLACE_WORDS = (
    "проспект проспекті вулиця вулиці улица улице провулок переулок бульвар площа площадь "
    "район місто город будинок будинки дом дома квартал набережна набережная шосе шоссе "
    "Україна Украина Дніпро Днепр область"
)


class VerdictError(ValueError):
    """LLM answer is not a valid verdict — the item must be shown unfiltered."""


@dataclass(frozen=True)
class Verdict:
    matched_rule_ids: list[int] = field(default_factory=list)
    personal_relevance: int = RELEVANCE_MIN
    reason: str = ""
    user_mention: str = ""  # the model's quote of the post naming the user's place, company or family


@dataclass(frozen=True)
class Resolution:
    decision: str
    rule_id: int | None = None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_verdict(raw: str) -> Verdict:
    """Parse `{"matched_rule_ids": [..], "personal_relevance": 0-10, "reason": ".."}`.

    Raises VerdictError on anything malformed, so the caller shows the item as is.
    """
    match = JSON_RE.search(raw or "")
    if not match:
        raise VerdictError(f"no JSON in the answer: {(raw or '')[:200]}")
    try:
        data = json.loads(match.group(0))
    except ValueError as e:
        raise VerdictError(f"invalid JSON: {match.group(0)[:200]}") from e
    if not isinstance(data, dict):
        raise VerdictError("the answer is not an object")

    ids = data.get("matched_rule_ids")
    if not isinstance(ids, list) or not all(_is_int(i) for i in ids):
        raise VerdictError(f"invalid matched_rule_ids: {ids!r}")

    relevance = data.get("personal_relevance")
    if isinstance(relevance, float) and relevance.is_integer():
        relevance = int(relevance)
    if not _is_int(relevance):
        raise VerdictError(f"invalid personal_relevance: {relevance!r}")
    relevance = max(RELEVANCE_MIN, min(RELEVANCE_MAX, relevance))

    return Verdict(
        matched_rule_ids=list(dict.fromkeys(ids)),
        personal_relevance=relevance,
        reason=str(data.get("reason") or "").strip(),
        user_mention=str(data.get("user_mention") or "").strip(),
    )


def _stems(text: str) -> list[str]:
    words = WORD_RE.findall(text.lower().translate(_FOLD))
    return [w[:MENTION_STEM] for w in words if len(w) >= MENTION_MIN_WORD]


def mention_in_text(mention: str, text: str) -> bool:
    """Every significant word of the quoted mention occurs in the post (by its beginning)."""
    quoted = _stems(mention)
    if not quoted:
        return False
    present = set(_stems(text))
    return all(stem in present for stem in quoted)


def mention_of_user(mention: str, profile: str) -> bool:
    """The quote names something from the user's profile (a street, district, company), not just "street"."""
    specific = set(_stems(mention)) - set(_stems(GENERIC_PLACE_WORDS))
    return bool(specific & set(_stems(profile)))


def ground_relevance(verdict: Verdict, text: str, profile: str | None) -> Verdict:
    """Cap the relevance unless the model's quote is in the post and names the user's place from the profile.

    Small models attribute the user's street to any news of their city, or quote another street;
    the quote check catches both.
    """
    if verdict.personal_relevance <= UNFOUNDED_RELEVANCE_MAX:
        return verdict
    mention = verdict.user_mention
    if mention_in_text(mention, text) and mention_of_user(mention, profile or ""):
        return verdict
    return replace(verdict, personal_relevance=UNFOUNDED_RELEVANCE_MAX)


def resolve_decision(
    matched_rule_ids: list[int],
    personal_relevance: int,
    active_rule_ids: set[int] | list[int],
    threshold: int,
) -> Resolution:
    """Hide the item if an active rule matched, unless it is personally important.

    Ids the LLM invented (not among active rules) are ignored.
    """
    active = set(active_rule_ids)
    matched = [rule_id for rule_id in matched_rule_ids if rule_id in active]
    if not matched or personal_relevance >= threshold:
        return Resolution(Decision.SHOW)
    return Resolution(Decision.HIDE, matched[0])
