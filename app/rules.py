"""Pure rule logic: parsing the LLM verdict and deciding whether a news item is hidden."""
import json
import re
from dataclasses import dataclass, field

from .db import Decision

JSON_RE = re.compile(r"\{.*\}", re.S)

RELEVANCE_MIN = 0
RELEVANCE_MAX = 10


class VerdictError(ValueError):
    """LLM answer is not a valid verdict — the item must be shown unfiltered."""


@dataclass(frozen=True)
class Verdict:
    matched_rule_ids: list[int] = field(default_factory=list)
    personal_relevance: int = RELEVANCE_MIN
    reason: str = ""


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
        raise VerdictError(f"нет JSON в ответе: {(raw or '')[:200]}")
    try:
        data = json.loads(match.group(0))
    except ValueError as e:
        raise VerdictError(f"некорректный JSON: {match.group(0)[:200]}") from e
    if not isinstance(data, dict):
        raise VerdictError("ответ не является объектом")

    ids = data.get("matched_rule_ids")
    if not isinstance(ids, list) or not all(_is_int(i) for i in ids):
        raise VerdictError(f"matched_rule_ids некорректен: {ids!r}")

    relevance = data.get("personal_relevance")
    if isinstance(relevance, float) and relevance.is_integer():
        relevance = int(relevance)
    if not _is_int(relevance):
        raise VerdictError(f"personal_relevance некорректен: {relevance!r}")
    relevance = max(RELEVANCE_MIN, min(RELEVANCE_MAX, relevance))

    return Verdict(
        matched_rule_ids=list(dict.fromkeys(ids)),
        personal_relevance=relevance,
        reason=str(data.get("reason") or "").strip(),
    )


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
