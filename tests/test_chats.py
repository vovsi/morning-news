"""Talks page: chat messages for the AI, topic heat from answers, combining topics, parsing the AI answers."""
import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app import chats, db
from app.config import settings
from app.db import PeerKind
from app.i18n import Lang, set_lang
from app.llm import LLMContextOverflow, LLMService
from app.telegram import ChatMessage

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=settings.timezone)
CHAT = {"id": 1, "peer_kind": PeerKind.CHANNEL, "tg_id": 555, "username": "town_chat", "title": "Town"}


@pytest.fixture(autouse=True)
def database():
    set_lang(Lang.RU)
    db.connect()
    db.execute("DELETE FROM chat_reports")
    yield
    db.close()


def msg(id_, sender, text, minutes=0, reply_to=None, topic=None, reactions=0, bot=False):
    return ChatMessage(id=id_, posted_at=T0 + timedelta(minutes=minutes), sender_id=sender, text=text,
                       reply_to=reply_to, topic=topic, reactions=reactions, bot=bot)


def test_short_and_bot_messages_are_noise():
    assert chats.is_noise(msg(1, 1, "+"))
    assert chats.is_noise(msg(1, 1, "  ахах да  "))
    assert chats.is_noise(msg(1, 1, "Перекрыли мост на Победы", bot=True))
    assert not chats.is_noise(msg(1, 1, "Перекрыли мост на Победы"))


def test_lines_are_anonymous_numbered_and_keep_answers():
    messages = [
        msg(10, 777, "На Победы перекрыли мост, пробка до центра"),
        msg(11, 888, "+", 1, reply_to=10),
        msg(12, 888, "Объезжайте через Набережную, там свободно", 2, reply_to=10, reactions=3),
        msg(13, 999, "А кто знает, почему воду отключили?", 3, reply_to=11),
        msg(14, 777, "Ещё и   на\nЛенина ремонт", 4, reply_to=5),  # answer to a message outside the period
    ]
    [lines] = chats.chat_lines(messages)
    assert lines == [
        "[1] У1 (10:00): На Победы перекрыли мост, пробка до центра",
        "[3] У2 (10:02) ↳1: Объезжайте через Набережную, там свободно +3",
        "[4] У3 (10:03) ↳ (раньше): А кто знает, почему воду отключили?",
        "[5] У1 (10:04) ↳ (раньше): Ещё и на Ленина ремонт",
    ]
    assert "777" not in "".join(lines)


def test_forum_topics_are_separate_streams():
    messages = [
        msg(1, 1, "Тема про транспорт: автобус 5 отменили", topic=100),
        msg(2, 2, "Тема про воду: завтра опять отключат", 1, topic=200),
        msg(3, 3, "Автобус 5 вернут с понедельника", 2, topic=100),
    ]
    streams = chats.chat_lines(messages)
    assert [[line.split("]")[0] for line in stream] for stream in streams] == [["[1", "[3"], ["[2"]]


def test_topic_heat_counts_every_answer_to_its_messages():
    messages = [
        msg(10, 1, "На Победы перекрыли мост, пробка до центра", reactions=2),
        msg(11, 2, "+", 1, reply_to=10),
        msg(12, 3, "Да, стоим уже полчаса", 2, reply_to=11, reactions=1),
        msg(13, 4, "Совсем другая тема про собак", 3),
    ]
    topic = chats.topic_of(CHAT, messages, {"title": "Мост", "summary": "s", "kind": "news", "messages": [1], "key": 1})
    assert topic.ids == {10, 11, 12}
    assert topic.senders == {1, 2, 3}
    assert topic.reactions == 3
    assert topic.link == "https://t.me/town_chat/10"
    assert chats.topic_of(CHAT, messages, {"title": "x", "summary": "", "kind": "news", "messages": [99], "key": 0}) is None


def test_basic_group_messages_have_no_links():
    basic = {**CHAT, "peer_kind": PeerKind.CHAT, "username": None}
    topic = chats.topic_of(basic, [msg(10, 1, "Что-то важное случилось")], {"title": "x", "summary": "", "kind": "news", "messages": [1], "key": 1})
    assert topic.link == ""


def test_combine_sums_sources_and_orders_by_importance():
    a = chats.Topic(chat="Town", chat_id=1, title="Мост", summary="", kind="news", ids={1, 2}, senders={7, 8},
                    reactions=2, link="https://t.me/a/1", first=T0, last=T0 + timedelta(hours=1))
    b = chats.Topic(chat="Village", chat_id=2, title="Мост", summary="", kind="news", ids={1}, senders={7},
                    reactions=1, link="https://t.me/b/1", first=T0 - timedelta(hours=1), last=T0)
    summary = {"topics": [
        {"title": "Мелочь", "summary": "", "kind": "opinion", "importance": 1, "novelty": "new", "why": "", "sources": [9]},
        {"title": "Мост перекрыт", "summary": "s", "kind": "news", "importance": 4, "novelty": "ongoing",
         "why": "w", "sources": [1, 2, 2]},
    ], "mood": "m"}
    [bridge, minor] = chats.combine(summary, [a, b])
    assert bridge["title"] == "Мост перекрыт"
    assert (bridge["messages"], bridge["people"], bridge["reactions"]) == (3, 3, 3)  # same ids in other chats count
    assert bridge["chats"] == ["Town", "Village"]
    assert [link["link"] for link in bridge["links"]] == ["https://t.me/a/1", "https://t.me/b/1"]
    assert bridge["first"] == (T0 - timedelta(hours=1)).isoformat()
    assert (minor["messages"], minor["links"]) == (0, [])


def test_period_since_last_report_and_capped():
    now = T0
    assert chats.period_since(None, now) == now - timedelta(hours=settings.chat_default_hours)
    assert chats.period_since(5, now) == now - timedelta(hours=5)
    assert chats.period_since(10_000, now) == now - timedelta(hours=settings.chat_max_hours)
    chats.save_report({"period_from": "x", "period_to": (now - timedelta(hours=3)).isoformat(),
                       "created_at": "x", "messages": 1, "topics": [{"title": "Мост"}]})
    assert chats.period_since(None, now) == now - timedelta(hours=3)
    assert chats.previous_titles() == ["Мост"]


def test_old_reports_are_dropped():
    for n in range(settings.keep_chat_reports + 3):
        chats.save_report({"period_from": "x", "period_to": T0.isoformat(), "created_at": "x", "messages": n, "topics": []})
    saved = chats.saved_reports()
    assert len(saved) == settings.keep_chat_reports
    assert saved[0]["messages"] == settings.keep_chat_reports + 2


def _service(answer):
    service = LLMService()

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return answer(user)

    service.chat = fake_chat
    return service


def test_map_answer_parsed_and_split_on_overflow():
    def answer(user):
        if user.count("\n") > 1:
            raise LLMContextOverflow("too long")
        n = int(user.split("[")[1].split("]")[0])
        return json.dumps({"topics": [
            {"title": f" «Тема {n}» ", "summary": "s", "kind": "gossip", "messages": [n, "x"], "key": n},
            {"title": " ", "summary": "", "kind": "news", "messages": [], "key": 0},
        ]})

    topics = asyncio.run(_service(answer).chat_topics("Town", ["[1] У1 (10:00): a", "[2] У2 (10:01): b"]))
    assert [(x["title"], x["kind"], x["messages"]) for x in topics] == [("Тема 1", "news", [1]), ("Тема 2", "news", [2])]


def test_summary_answer_is_clamped():
    raw = json.dumps({"topics": [
        {"title": "Мост", "summary": "s", "kind": "alert", "importance": 9, "novelty": "old", "why": "", "sources": [1, "2"]},
    ], "mood": " спокойно "})
    seen = {}

    def answer(user):
        seen["user"] = user
        return raw

    result = asyncio.run(_service(answer).chat_summary(["[T1] …"], ["Вода"], "живу в центре"))
    assert result["mood"] == "спокойно"
    assert result["topics"][0] | {} == {"title": "Мост", "summary": "s", "kind": "alert", "importance": 5,
                                       "novelty": "new", "why": "", "sources": [1]}
    assert "• Вода" in seen["user"] and "живу в центре" in seen["user"]


def test_reduce_drops_the_cooler_half_on_overflow():
    runner = chats.ChatsRunner(LLMService(), None)
    sizes = []

    async def fake_summary(entries, previous, profile=None):
        sizes.append(len(entries))
        if len(entries) > 10:
            raise LLMContextOverflow("too long")
        return {"topics": [], "mood": ""}

    runner.llm.chat_summary = fake_summary
    topics = [chats.Topic(chat="c", title=f"t{n}", summary="", kind="news", ids=set(range(n))) for n in range(40)]
    _, kept = asyncio.run(runner._reduce(topics, None))
    assert sizes == [40, 20, 10]
    assert kept[0].title == "t39"  # the hottest first
