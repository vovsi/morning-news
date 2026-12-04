""""Don't show similar": find out why a news item got into the feed and check that a fix catches it."""
from dataclasses import dataclass

from .config import settings
from .db import Decision
from .llm import LLMService
from .rules import Verdict, resolve_decision


class Cause:
    CAUGHT = "caught"        # the current rules already hide it: the feed was filtered before they changed
    RELEVANCE = "relevance"  # a rule matched, but the item was judged to concern the user personally
    MISSED = "missed"        # no rule matched it


@dataclass(frozen=True)
class Diagnosis:
    cause: str
    rule_id: int | None = None  # the rule that hides it / would hide it (CAUGHT, RELEVANCE)
    rule_ids: tuple[int, ...] = ()  # all rules that matched
    reason: str = ""            # the filter's explanation


def diagnose(verdict: Verdict, rules: list[dict]) -> Diagnosis:
    """Why the item is in the feed, judging by the filter's verdict on it with the current rules."""
    active = {rule["id"] for rule in rules}
    matched = [rule_id for rule_id in verdict.matched_rule_ids if rule_id in active]
    if not matched:
        return Diagnosis(Cause.MISSED, reason=verdict.reason)
    resolution = resolve_decision(matched, verdict.personal_relevance, active, settings.personal_relevance_threshold)
    if resolution.decision == Decision.HIDE:
        return Diagnosis(Cause.CAUGHT, resolution.rule_id, tuple(matched), verdict.reason)
    return Diagnosis(Cause.RELEVANCE, matched[0], tuple(matched), verdict.reason)


def hides(verdict: Verdict, rules: list[dict], rule_id: int | None = None) -> bool:
    """The verdict hides the item — by `rule_id` if given, else by any of `rules`."""
    active = {rule["id"] for rule in rules}
    matched = [i for i in verdict.matched_rule_ids if i in active and (rule_id is None or i == rule_id)]
    resolution = resolve_decision(matched, verdict.personal_relevance, active, settings.personal_relevance_threshold)
    return resolution.decision == Decision.HIDE


async def check(
    llm: LLMService, text: str, channel_title: str, rules: list[dict], profile: str | None,
    rule_id: int | None = None,
) -> bool:
    """Ask the filter again: does it hide this item now?"""
    verdict = await llm.decide(text, channel_title, rules, profile)
    return hides(verdict, rules, rule_id)
