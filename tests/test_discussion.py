""""Ask a question": the user's chat with the AI about a news item, kept in the database."""
import asyncio

import pytest
from fastapi import HTTPException

from app import db, main
from app.db import Decision, DigestStatus, DiscussionRole
from app.llm import LLMError, LLMService


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    yield
    db.close()


def _item(text: str = "Курс доллара вырос до 42 гривен") -> int:
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)",
        (DigestStatus.DONE, db.now_iso(), db.now_iso(), db.now_iso()),
    )
    return db.execute(
        "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, text_html, decision) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (digest_id, "Канал", 1, db.now_iso(), text, Decision.SHOW),
    )


def test_question_and_answer_are_saved_and_history_is_sent(monkeypatch):
    item_id = _item()
    calls = []

    async def fake_discuss(text, channel_title, history, question, profile):
        calls.append({"text": text, "history": [m["content"] for m in history], "question": question})
        return f"Ответ на «{question}»"

    monkeypatch.setattr(main.llm, "discuss_post", fake_discuss)
    asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="  Почему?  ")))
    result = asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="А дальше?")))

    assert [(m["role"], m["content"]) for m in result["messages"]] == [
        (DiscussionRole.USER, "Почему?"),
        (DiscussionRole.ASSISTANT, "Ответ на «Почему?»"),
        (DiscussionRole.USER, "А дальше?"),
        (DiscussionRole.ASSISTANT, "Ответ на «А дальше?»"),
    ]
    assert calls[0] == {"text": "Курс доллара вырос до 42 гривен", "history": [], "question": "Почему?"}
    assert calls[1]["history"] == ["Почему?", "Ответ на «Почему?»"]
    assert asyncio.run(main.items_discussion(item_id))["messages"] == result["messages"]


def test_failed_answer_saves_nothing(monkeypatch):
    item_id = _item()

    async def failing(*_):
        raise LLMError("LM Studio is down")

    monkeypatch.setattr(main.llm, "discuss_post", failing)
    with pytest.raises(LLMError):
        asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="Почему?")))
    assert asyncio.run(main.items_discussion(item_id))["messages"] == []


def test_empty_question_is_refused():
    item_id = _item()
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="   ")))
    assert e.value.status_code == 400


def test_clear_and_cascade_with_the_feed(monkeypatch):
    item_id = _item()

    async def fake_discuss(*_):
        return "Ответ"

    monkeypatch.setattr(main.llm, "discuss_post", fake_discuss)
    asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="Почему?")))
    asyncio.run(main.items_discussion_clear(item_id))
    assert asyncio.run(main.items_discussion(item_id))["messages"] == []

    asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="Почему?")))
    db.execute("DELETE FROM digests")
    assert db.query("SELECT * FROM item_discussions WHERE item_id = ?", (item_id,)) == []


def test_feed_counts_questions(monkeypatch):
    item_id = _item()

    async def fake_discuss(*_):
        return "Ответ"

    monkeypatch.setattr(main.llm, "discuss_post", fake_discuss)
    asyncio.run(main.items_discussion_ask(item_id, main.QuestionIn(text="Почему?")))
    digest = db.query_one("SELECT * FROM digests ORDER BY id DESC LIMIT 1")
    assert main._digest_payload(digest)["items"][0]["questions"] == 1


def test_discuss_post_sends_post_history_and_question():
    service = LLMService()
    sent = {}

    async def fake_ask(messages, schema=None, max_tokens=None, temperature=0):
        sent["messages"] = messages
        return "  Ответ  "

    service._ask = fake_ask
    history = [
        {"role": DiscussionRole.USER, "content": "Почему?"},
        {"role": DiscussionRole.ASSISTANT, "content": "Потому что"},
    ]
    try:
        answer = asyncio.run(service.discuss_post("Текст новости", "Канал", history, "А дальше?", None))
    finally:
        asyncio.run(service.close())
    assert answer == "Ответ"
    messages = sent["messages"]
    assert messages[0]["role"] == "system" and "Текст новости" in messages[0]["content"]
    assert [(m["role"], m["content"]) for m in messages[1:]] == [
        ("user", "Почему?"), ("assistant", "Потому что"), ("user", "А дальше?"),
    ]
