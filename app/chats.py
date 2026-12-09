"""Talks page: "what people talk about" in group chats.

Not news sources: the chats never reach the feed, the rules or the archive. A report reads the chats
for a period and the AI makes a short list of topics out of them in two steps:
1. map — each piece of a chat (messages that fit into one request) gives its topics and their messages;
2. reduce — the topics of all chats are combined, ranked and told plainly.
Participants are anonymous for the AI ("P3"). How hot a topic is (messages, participants, reactions)
is counted from the messages themselves: the AI's messages of the topic plus every answer to them.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import db
from .config import settings
from .i18n import t
from .llm import LLMContextOverflow, LLMError, LLMService, _prompts
from .profile import user_profile
from .telegram import ChatMessage, TelegramError, TelegramService, chat_link
from .weekly import _parts

log = logging.getLogger("morning-news.chats")

SPACES_RE = re.compile(r"\s+")
# Links of a topic shown at most.
MAX_LINKS = 5
# The final request is not cut below this many topics: the hottest ones.
MIN_REDUCE_TOPICS = 5


class ChatsError(Exception):
    pass


class ChatsNothingNew(ChatsError):
    """Nothing to report for the period: not a failure."""


class Phase:
    READING = "reading"
    MAP = "map"
    REDUCE = "reduce"


@dataclass
class Topic:
    """A topic of one chat found by the map step, with the messages it covers."""
    chat: str
    title: str
    summary: str
    kind: str
    ids: set[int] = field(default_factory=set)
    senders: set[int] = field(default_factory=set)
    reactions: int = 0
    link: str = ""
    first: datetime | None = None
    last: datetime | None = None
    chat_id: int = 0

    @property
    def heat(self) -> int:
        return len(self.ids) + 2 * len(self.senders) + self.reactions


def is_noise(message: ChatMessage) -> bool:
    """Bots and short replies ("+", "lol", "да") never reach the AI; they still count in how hot a topic is."""
    return message.bot or len(message.text.strip()) < settings.chat_min_chars


def members(messages: list[ChatMessage]) -> dict[int | None, str]:
    """Anonymous labels of the participants in the order they first wrote."""
    label = _prompts()["chat_member"]
    result: dict[int | None, str] = {}
    for message in messages:
        if message.sender_id not in result:
            result[message.sender_id] = label.format(n=len(result) + 1)
    return result


def chat_lines(messages: list[ChatMessage]) -> list[list[str]]:
    """The chat's messages for the AI, one stream per forum topic: "[12] P3 (14:05) ↳11: text +4".

    Numbers are positions in `messages` (1-based), so the AI's answer points back at them.
    Noise is left out; an answer to a message the AI doesn't see is marked as an answer to something earlier.
    """
    p = _prompts()
    labels = members(messages)
    number = {m.id: n for n, m in enumerate(messages, 1)}
    shown = {m.id for m in messages if not is_noise(m)}
    streams: dict[int | None, list[str]] = {}
    for n, m in enumerate(messages, 1):
        if m.id not in shown:
            continue
        reply = ""
        if m.reply_to is not None:
            reply = f" ↳{number[m.reply_to]}" if m.reply_to in shown else f" {p['chat_earlier']}"
        text = SPACES_RE.sub(" ", m.text).strip()[:settings.chat_message_chars]
        time = m.posted_at.astimezone(settings.timezone).strftime("%H:%M")
        reactions = f" +{m.reactions}" if m.reactions else ""
        streams.setdefault(m.topic, []).append(f"[{n}] {labels[m.sender_id]} ({time}){reply}: {text}{reactions}")
    return list(streams.values())


def topic_of(chat: dict[str, Any], messages: list[ChatMessage], found: dict) -> Topic | None:
    """A map step topic with its messages: those the AI named plus every answer to them, however deep."""
    by_number = {n: m for n, m in enumerate(messages, 1)}
    ids = {by_number[n].id for n in found["messages"] if n in by_number}
    key = by_number.get(found.get("key"))
    if key is not None:
        ids.add(key.id)
    if not ids:
        return None
    for m in messages:  # oldest first: an answer comes after what it answers
        if m.reply_to in ids:
            ids.add(m.id)
    covered = [m for m in messages if m.id in ids]
    key = key or covered[0]
    return Topic(
        chat=chat["title"],
        chat_id=chat["id"],
        title=found["title"],
        summary=found["summary"],
        kind=found["kind"],
        ids=ids,
        senders={m.sender_id for m in covered if m.sender_id is not None},
        reactions=sum(m.reactions for m in covered),
        link=chat_link(chat, key.id),
        first=covered[0].posted_at,
        last=covered[-1].posted_at,
    )


def reduce_entries(topics: list[Topic]) -> list[str]:
    p = _prompts()
    return [
        p["chat_topic_entry"].format(
            n=n, chat=topic.chat, messages=len(topic.ids), people=len(topic.senders),
            reactions=topic.reactions, kind=topic.kind,
        ) + f" — {topic.title}: {topic.summary}"
        for n, topic in enumerate(topics, 1)
    ]


def combine(summary: dict, topics: list[Topic]) -> list[dict]:
    """The final topics with the stats and links of the map topics they are made of, most important first."""
    result = []
    for entry in summary["topics"]:
        parts = [topics[n - 1] for n in dict.fromkeys(entry["sources"]) if 1 <= n <= len(topics)]
        ids = {(topic.chat_id, i) for topic in parts for i in topic.ids}
        senders = {(topic.chat_id, s) for topic in parts for s in topic.senders}
        links = []
        for topic in sorted(parts, key=lambda x: x.heat, reverse=True):
            if topic.link and topic.link not in {link["link"] for link in links}:
                links.append({"chat": topic.chat, "link": topic.link, "title": topic.title})
        times = [x for topic in parts for x in (topic.first, topic.last) if x]
        result.append({
            **{key: entry[key] for key in ("title", "summary", "kind", "importance", "novelty", "why")},
            "messages": len(ids),
            "people": len(senders),
            "reactions": sum(topic.reactions for topic in parts),
            "chats": list(dict.fromkeys(topic.chat for topic in parts)),
            "links": links[:MAX_LINKS],
            "first": min(times).isoformat() if times else None,
            "last": max(times).isoformat() if times else None,
        })
    # The AI's order within the same importance: it knows best what matters.
    result.sort(key=lambda x: -x["importance"])
    return result


def period_since(hours: int | None, now: datetime) -> datetime:
    """Since the end of the last report (or the default hours), or the given hours back; never longer than the maximum."""
    if hours:
        since = now - timedelta(hours=hours)
    else:
        last = db.query_one("SELECT period_to FROM chat_reports ORDER BY id DESC LIMIT 1")
        since = datetime.fromisoformat(last["period_to"]) if last else now - timedelta(hours=settings.chat_default_hours)
    return max(since, now - timedelta(hours=settings.chat_max_hours))


def _row_view(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {"id": row["id"], **json.loads(row["report"])}


def report(report_id: int | None = None) -> dict | None:
    if report_id is None:
        return _row_view(db.query_one("SELECT * FROM chat_reports ORDER BY id DESC LIMIT 1"))
    return _row_view(db.query_one("SELECT * FROM chat_reports WHERE id = ?", (report_id,)))


def saved_reports() -> list[dict]:
    return [
        {"id": row["id"], "period_from": row["period_from"], "period_to": row["period_to"],
         "messages": row["messages"], "topics": len(json.loads(row["report"]).get("topics") or [])}
        for row in db.query("SELECT * FROM chat_reports ORDER BY id DESC")
    ]


def save_report(data: dict) -> int:
    report_id = db.execute(
        "INSERT INTO chat_reports(period_from, period_to, created_at, messages, report, model) VALUES(?, ?, ?, ?, ?, ?)",
        (data["period_from"], data["period_to"], data["created_at"], data["messages"],
         json.dumps(data, ensure_ascii=False), data.get("model")),
    )
    db.execute(
        "DELETE FROM chat_reports WHERE id NOT IN (SELECT id FROM chat_reports ORDER BY id DESC LIMIT ?)",
        (settings.keep_chat_reports,),
    )
    return report_id


def previous_titles() -> list[str]:
    last = report()
    return [topic["title"] for topic in (last or {}).get("topics") or []]


class ChatsRunner:
    def __init__(self, llm: LLMService, telegram: TelegramService) -> None:
        self.llm = llm
        self.telegram = telegram
        self.running = False
        self.phase: str | None = None
        self.done = 0
        self.total = 0
        self.error: str | None = None
        self.nothing_new = False  # the last run ended with nothing to report (the reason is in `error`)
        self.report_id: int | None = None  # the report the last run made
        self._task: asyncio.Task | None = None

    def state(self) -> dict[str, Any]:
        return {
            "running": self.running, "phase": self.phase, "done": self.done, "total": self.total,
            "error": self.error, "nothing_new": self.nothing_new, "report_id": self.report_id,
        }

    async def start(self, hours: int | None) -> None:
        if self.running:
            raise ChatsError(t("chats.running"))
        if not db.query_one("SELECT id FROM chat_sources LIMIT 1"):
            raise ChatsError(t("chats.no_sources"))
        await self.telegram.authorized_client()  # fail fast
        self.running, self.phase, self.done, self.total, self.error = True, Phase.READING, 0, 0, None
        self.nothing_new = False
        # The task inherits the request's language (context variable).
        self._task = asyncio.create_task(self._run(hours))

    async def _read(self, since: datetime, until: datetime) -> list[tuple[dict, list[ChatMessage], str | None]]:
        sources = db.query("SELECT * FROM chat_sources ORDER BY title COLLATE NOCASE")
        self.total = len(sources)
        slots = asyncio.Semaphore(settings.tg_concurrency)

        async def read(chat: dict) -> tuple[dict, list[ChatMessage], str | None]:
            async with slots:
                try:
                    messages = await self.telegram.fetch_chat_messages(chat, since, until, settings.chat_max_messages)
                    result = (chat, messages, None)
                except Exception as e:  # noqa: BLE001 — one chat must not stop the others
                    log.warning("chat read failed for %s: %s", chat["title"], e)
                    result = (chat, [], str(e))
            self.done += 1
            return result

        read_chats = await asyncio.gather(*(read(chat) for chat in sources))
        if all(error for _, _, error in read_chats):
            raise TelegramError(t("chats.all_failed", errors="; ".join(f"{c['title']}: {e}" for c, _, e in read_chats)))
        return read_chats

    async def _map(self, read_chats: list[tuple[dict, list[ChatMessage], str | None]]) -> list[Topic]:
        jobs = [
            (chat, messages, part)
            for chat, messages, _ in read_chats
            for stream in chat_lines(messages)
            for part in _parts(stream, settings.chat_part_chars)
        ]
        if not jobs:
            raise ChatsNothingNew(t("chats.no_messages"))
        self.phase, self.done, self.total = Phase.MAP, 0, len(jobs)
        slots = asyncio.Semaphore(settings.llm_concurrency)

        async def topics_of(chat: dict, messages: list[ChatMessage], part: list[str]) -> list[Topic]:
            async with slots:
                found = await self.llm.chat_topics(chat["title"], part)
            self.done += 1
            return [topic for topic in (topic_of(chat, messages, f) for f in found) if topic]

        per_job = await asyncio.gather(*(topics_of(*job) for job in jobs))
        return [topic for topics in per_job for topic in topics]

    async def _reduce(self, topics: list[Topic], profile: str | None) -> tuple[dict, list[Topic]]:
        """The final summary of the hottest topics; on context overflow the cooler half is dropped."""
        self.phase, self.done, self.total = Phase.REDUCE, 0, 1
        topics = sorted(topics, key=lambda x: x.heat, reverse=True)[:settings.chat_reduce_topics]
        previous = previous_titles()
        while True:
            try:
                summary = await self.llm.chat_summary(reduce_entries(topics), previous, profile)
                break
            except LLMContextOverflow:
                if len(topics) <= MIN_REDUCE_TOPICS:
                    raise
                topics = topics[:max(MIN_REDUCE_TOPICS, len(topics) // 2)]
                log.info("context overflow, chat summary cut to the %s hottest topics", len(topics))
        self.done = 1
        return summary, topics

    async def _run(self, hours: int | None) -> None:
        try:
            now = datetime.now(settings.timezone)
            since = period_since(hours, now)
            read_chats = await self._read(since, now)
            topics = await self._map(read_chats)
            if not topics:
                raise ChatsNothingNew(t("chats.no_topics"))
            summary, topics = await self._reduce(topics, user_profile())
            final = combine(summary, topics)
            if not final:
                raise ChatsNothingNew(t("chats.no_topics"))
            try:
                model = await self.llm.current_model()
            except LLMError:
                model = None
            self.report_id = save_report({
                "period_from": since.isoformat(),
                "period_to": now.isoformat(),
                "created_at": datetime.now(settings.timezone).isoformat(),
                "messages": sum(len(messages) for _, messages, _ in read_chats),
                "useful": sum(1 for _, messages, _ in read_chats for m in messages if not is_noise(m)),
                "chats": [
                    {"title": chat["title"], "messages": len(messages), "error": error}
                    for chat, messages, error in read_chats
                ],
                "topics": final,
                "mood": summary["mood"],
                "model": model,
            })
        except ChatsNothingNew as e:
            self.error, self.nothing_new = str(e), True
        except (ChatsError, TelegramError, LLMError) as e:
            self.error = str(e)
        except Exception as e:  # noqa: BLE001 — the error is shown on the page
            log.exception("chat report failed")
            self.error = str(e)
        finally:
            self.running, self.phase = False, None
