"""Digest of a period: news split into parts for the AI, the period's bounds, parsing of the shifts."""
import asyncio
import json
from datetime import date, datetime

import pytest

from app import weekly
from app.config import settings
from app.llm import LLMContextOverflow, LLMError, LLMService


def test_parts_keep_order_and_limit():
    entries = ["a" * 40, "b" * 40, "c" * 40, "d" * 100]
    parts = weekly._parts(entries, 90)
    assert parts == [["a" * 40, "b" * 40], ["c" * 40], ["d" * 100]]


def test_default_period_is_current_week():
    now = datetime(2026, 12, 6, 15, 30, tzinfo=settings.timezone)  # Sunday
    assert weekly.week_bounds(now) == (date(2026, 11, 30), date(2026, 12, 6))


def test_period_bounds_cover_whole_days_up_to_now():
    now = datetime(2026, 12, 6, 15, 30, tzinfo=settings.timezone)
    start, end = weekly.period_bounds(date(2026, 12, 3), date(2026, 12, 1), now)  # swapped
    assert start == datetime(2026, 12, 1, tzinfo=settings.timezone)
    assert end == datetime(2026, 12, 4, tzinfo=settings.timezone)
    assert weekly.period_bounds(date(2026, 12, 5), date(2026, 12, 6), now)[1] == now


def _service(answer):
    service = LLMService()

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return answer(user) if callable(answer) else answer

    service.chat = fake_chat
    return service


def test_shifts_parsed_without_count_limit():
    shifts = [{"title": f"«Сдвиг {n}»", "summary": "s", "facts": ["f1", " ", "f2", "f3", "f4"],
               "week": "w", "month": "m", "year": "y", "personal": " Ваша зарплата в долларах ",
               "actions": ["Проверить", ""]} for n in range(5)]
    shifts.insert(1, {"title": " ", "summary": "", "week": "", "month": "", "year": ""})
    service = _service(json.dumps({"shifts": shifts, "noise": "реклама"}, ensure_ascii=False))
    result = asyncio.run(service.weekly_shifts("• событие"))
    assert [s["title"] for s in result["shifts"]] == [f"Сдвиг {n}" for n in range(5)]
    assert result["noise"] == "реклама"
    assert result["shifts"][0]["facts"] == ["f1", "f2", "f3"]
    assert result["shifts"][0]["actions"] == ["Проверить"]
    assert result["shifts"][0]["personal"] == "Ваша зарплата в долларах"


def test_shifts_without_any_raise():
    with pytest.raises(LLMError):
        asyncio.run(_service('{"shifts": [], "noise": ""}').weekly_shifts("• событие"))


def test_notes_split_on_overflow_and_skip_empty():
    def answer(user):
        if user.count("\n\n") >= 1:
            raise LLMContextOverflow("too long")
        return "—" if "шум" in user else f"• {user}"

    notes = asyncio.run(_service(answer).weekly_notes(["новость 1", "шум", "новость 2"]))
    assert notes == "• новость 1\n• новость 2"


def test_notes_get_the_user_profile():
    seen = []

    def answer(user):
        seen.append(user)
        return "• событие"

    asyncio.run(_service(answer).weekly_notes(["новость"], "Город и район: Днепр"))
    assert "Город и район: Днепр" in seen[0] and seen[0].endswith("новость")


def test_day_runs_join_consecutive_days():
    days = [date(2026, 12, 5), date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)]
    assert weekly.day_runs(days) == [(date(2026, 12, 1), date(2026, 12, 3)), (date(2026, 12, 5), date(2026, 12, 5))]
