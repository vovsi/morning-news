"""Weekly digest: news split into parts for the AI, the week's bounds, parsing of the shifts."""
import asyncio
import json
from datetime import datetime

import pytest

from app import weekly
from app.config import settings
from app.llm import LLMContextOverflow, LLMError, LLMService


def test_parts_keep_order_and_limit():
    entries = ["a" * 40, "b" * 40, "c" * 40, "d" * 100]
    parts = weekly._parts(entries, 90)
    assert parts == [["a" * 40, "b" * 40], ["c" * 40], ["d" * 100]]


def test_week_starts_on_monday_midnight():
    now = datetime(2026, 12, 6, 15, 30, tzinfo=settings.timezone)  # Sunday
    start, end = weekly.week_bounds(now)
    assert start == datetime(2026, 11, 30, tzinfo=settings.timezone)
    assert end == now


def _service(answer):
    service = LLMService()

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return answer(user) if callable(answer) else answer

    service.chat = fake_chat
    return service


def test_shifts_parsed_and_cut_to_three():
    shifts = [{"title": f"«Сдвиг {n}»", "summary": "s", "facts": ["f1", " ", "f2", "f3", "f4"],
               "week": "w", "month": "m", "year": "y", "actions": ["Проверить", ""]} for n in range(5)]
    shifts.insert(1, {"title": " ", "summary": "", "week": "", "month": "", "year": ""})
    service = _service(json.dumps({"shifts": shifts, "noise": "реклама"}, ensure_ascii=False))
    result = asyncio.run(service.weekly_shifts("• событие"))
    assert [s["title"] for s in result["shifts"]] == ["Сдвиг 0", "Сдвиг 1", "Сдвиг 2"]
    assert result["noise"] == "реклама"
    assert result["shifts"][0]["facts"] == ["f1", "f2", "f3"]
    assert result["shifts"][0]["actions"] == ["Проверить"]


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
