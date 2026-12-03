"""Context overflow of the model: the post text is cut down until the prompt fits."""
import asyncio

import pytest

from app import db
from app.llm import MIN_POST_CHARS, LLMContextOverflow, LLMService


@pytest.fixture(autouse=True)
def database():
    db.connect()
    yield
    db.close()


def _service(fits: int) -> tuple[LLMService, list[int]]:
    service, sizes = LLMService(), []

    async def fake_chat(system, user, schema=None, max_tokens=None):
        sizes.append(len(user))
        if len(user) > fits:
            raise LLMContextOverflow("LM Studio returned 400: Context size has been exceeded.")
        return '{"matched_rule_ids": [], "personal_relevance": 0, "reason": ""}'

    service.chat = fake_chat
    return service, sizes


def test_decide_retries_with_shorter_post():
    service, sizes = _service(fits=1500)
    verdict = asyncio.run(service.decide("x" * 4000, "Ch", [{"id": 1, "rule": "r"}], None))
    assert verdict.matched_rule_ids == []
    assert len(sizes) == 3 and sizes[-1] <= 1500


def test_decide_gives_up_below_min_chars():
    service, _ = _service(fits=MIN_POST_CHARS - 1)
    with pytest.raises(LLMContextOverflow):
        asyncio.run(service.decide("x" * 4000, "Ch", [{"id": 1, "rule": "r"}], None))


def test_overflow_with_parallel_requests_is_retried_alone():
    """The context is shared by parallel requests: the one that overflowed runs again alone, uncut."""
    service, calls = LLMService(), []

    async def fake_complete(payload, schema):
        await asyncio.sleep(0.01)
        calls.append(service._gate.active)  # a request running alone is not counted as active
        if service._gate.active > 1:
            raise LLMContextOverflow("Context size has been exceeded.")
        return "ok"

    service._complete = fake_complete
    service.current_model = lambda: asyncio.sleep(0, "m")

    async def run():
        return await asyncio.gather(service.chat("s", "a"), service.chat("s", "b"))

    assert asyncio.run(run()) == ["ok", "ok"]
    assert calls == [2, 1, 0]  # first overflowed alongside the second, then ran alone


def test_overflow_alone_is_raised():
    service = LLMService()

    async def fake_complete(payload, schema):
        raise LLMContextOverflow("Context size has been exceeded.")

    service._complete = fake_complete
    service.current_model = lambda: asyncio.sleep(0, "m")
    with pytest.raises(LLMContextOverflow):
        asyncio.run(service.chat("s", "a"))
