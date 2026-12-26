"""A model loaded with thinking on: it is switched off, and an answer that lands in the thoughts is still read."""
import asyncio
import json

import httpx

from app.llm import LLMService

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
ANSWER = '{"ok": true}'


def chat(monkeypatch, handler, schema=None) -> tuple[str, list[dict]]:
    sent: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return handler(sent[-1])

    async def model() -> str:
        return "test-model"

    async def run() -> str:
        service = LLMService()
        await service.close()
        service._http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        monkeypatch.setattr(service, "current_model", model)
        try:
            return await service.chat("system", "user", schema)
        finally:
            await service.close()

    return asyncio.run(run()), sent


def reply(content: str, reasoning: str = "") -> httpx.Response:
    message = {"content": content, "reasoning_content": reasoning}
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}]})


def test_thinking_is_switched_off(monkeypatch):
    answer, sent = chat(monkeypatch, lambda p: reply("hi"))
    assert answer == "hi"
    assert [p["reasoning_effort"] for p in sent] == ["none"]


def test_json_answer_is_taken_from_the_thoughts(monkeypatch):
    assert chat(monkeypatch, lambda p: reply("", ANSWER), SCHEMA)[0] == ANSWER


def test_free_text_thoughts_are_not_an_answer(monkeypatch):
    assert chat(monkeypatch, lambda p: reply("", "Thinking Process: ..."))[0] == ""


def test_server_that_rejects_the_switch_keeps_the_schema(monkeypatch):
    def handler(payload):
        if "reasoning_effort" in payload:
            return httpx.Response(400, text="Unsupported parameter: reasoning_effort")
        return reply(ANSWER)

    answer, sent = chat(monkeypatch, handler, SCHEMA)
    assert answer == ANSWER
    assert len(sent) == 2 and "response_format" in sent[1]
