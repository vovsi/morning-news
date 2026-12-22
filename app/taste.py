"""The user's taste: their marks on the news and the filter systems that learn from them (2.0, 3.0, 4.0).

The user only presses "Not interesting" (or "More like this") and scrolls on. Every system keeps its own marks,
so they can be tried one after another independently; until there are marks, all of them start from "About me".
The math is in app/ranking.py, the choice of a feed's news is in app/digest.py.
"""
import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

from . import db, profile as user_info, ranking
from .config import settings
from .db import FilterSystem, Mark, SettingKey
from .i18n import t
from .llm import LLMError, LLMService
from .ranking import Score

log = logging.getLogger("morning-news.taste")

NEWS_PER_DAY_MIN = 5
NEWS_PER_DAY_MAX = 500

# How much each mark teaches. News just scrolled past are a weak "fine": the user may skip the button.
MARK_WEIGHTS = {Mark.DISLIKED: 1.0, Mark.LIKED: 1.5, Mark.RESTORED: 1.5, Mark.OPENED: 0.8, Mark.SEEN: 0.4}
HINT_WEIGHT = 1.0  # a topic from "About me" or COMMON_DISLIKES
# Known to be uninteresting before any mark: ads and the like. The embedding model is multilingual, one language is enough.
COMMON_DISLIKES = (
    "Реклама: курс, обучение, скидка, цена, запишитесь по ссылке",
    "Реклама. Купить со скидкой по промокоду, заказать доставку",
    "Розыгрыш призов: подпишись на канал и участвуй",
    "Подписывайтесь на наш канал, подборка каналов",
    "Вакансия: требуются сотрудники, зарплата, пишите в личные сообщения",
    "Продажа квартир, жилой комплекс, рассрочка",
)
MAX_EXAMPLES = 1500  # latest marks used

# 4.0: news rated in one request, latest marks shown to the AI, characters of each.
RATE_BATCH = 10
RECENT_DISLIKED = 12
RECENT_LIKED = 8
SHORT_CHARS = 140
# The memo is rewritten after this many new marks made with a button, at most this many marks at once.
MEMO_MIN_MARKS = 3
MEMO_BATCH = 40

STATS_DAYS = 7


@dataclass(frozen=True)
class News:
    channel: str
    text: str


def short(text: str, limit: int = SHORT_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


# ---------- settings ----------

def system() -> str:
    value = db.get_setting(SettingKey.FILTER_SYSTEM)
    return value if value in FilterSystem.ALL else FilterSystem.DEFAULT


def news_per_day() -> int:
    try:
        return int(db.get_setting(SettingKey.NEWS_PER_DAY) or settings.news_per_day)
    except ValueError:
        return settings.news_per_day


def save_settings(system_id: str | None, per_day: int | None) -> None:
    if system_id is not None:
        if system_id not in FilterSystem.ALL:
            raise ValueError(t("taste.unknown_system"))
        db.set_setting(SettingKey.FILTER_SYSTEM, system_id)
    if per_day is not None:
        if not NEWS_PER_DAY_MIN <= per_day <= NEWS_PER_DAY_MAX:
            raise ValueError(t("taste.bad_per_day", low=NEWS_PER_DAY_MIN, high=NEWS_PER_DAY_MAX))
        db.set_setting(SettingKey.NEWS_PER_DAY, str(per_day))


# ---------- marks ----------

def put_mark(system_id: str, item_id: int, channel: str, text: str, mark: str) -> None:
    """Remember what the user did with a news item. Seeing or opening it never replaces a mark made with a button."""
    if not text.strip():
        return
    now = db.now_iso()
    weaker = {Mark.SEEN: (Mark.SEEN,), Mark.OPENED: (Mark.SEEN, Mark.OPENED)}.get(mark)
    condition = f" WHERE taste_marks.mark IN ({','.join('?' * len(weaker))})" if weaker else ""
    db.execute(
        "INSERT INTO taste_marks(system, item_id, channel, text, mark, created_at, updated_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(system, item_id) DO UPDATE SET "
        f"mark = excluded.mark, updated_at = excluded.updated_at{condition}",
        (system_id, item_id, channel, text[:settings.embedding_chars], mark, now, now, *(weaker or ())),
    )


def drop_mark(system_id: str, item_id: int, seen: bool) -> None:
    """Undo a mark made with a button: the news is just a seen one again, or one never seen."""
    if seen:
        db.execute(
            "UPDATE taste_marks SET mark = ?, updated_at = ? WHERE system = ? AND item_id = ?",
            (Mark.SEEN, db.now_iso(), system_id, item_id),
        )
    else:
        db.execute("DELETE FROM taste_marks WHERE system = ? AND item_id = ?", (system_id, item_id))


def forget(system_id: str) -> None:
    """Start the learning of a system over."""
    db.execute("DELETE FROM taste_marks WHERE system = ?", (system_id,))
    if system_id == FilterSystem.EDITOR:
        db.set_setting(SettingKey.TASTE_MEMO, None)


def stats() -> dict[str, dict[str, Any]]:
    """Per system: how many news it showed were seen and how many of them were not interesting, in all and by day."""
    result = {
        system_id: {"seen": 0, **{mark: 0 for mark in Mark.EXPLICIT}, "days": {}} for system_id in FilterSystem.ALL
    }
    for row in db.query("SELECT system, mark, created_at FROM taste_marks ORDER BY created_at"):
        entry = result.get(row["system"])
        if entry is None:
            continue
        if row["mark"] in Mark.EXPLICIT:
            entry[row["mark"]] += 1
        if row["mark"] in Mark.SHOWN:
            entry["seen"] += 1
            day = datetime.fromisoformat(row["created_at"]).astimezone(settings.timezone).date().isoformat()
            counts = entry["days"].setdefault(day, {"seen": 0, "disliked": 0})
            counts["seen"] += 1
            counts["disliked"] += row["mark"] == Mark.DISLIKED
    for entry in result.values():
        entry["days_total"] = len(entry["days"])
        entry["days"] = [{"day": day, **counts} for day, counts in entry["days"].items()][-STATS_DAYS:]
    return result


# ---------- memo of the AI editor (4.0) ----------

def memo() -> dict[str, str]:
    """{"text": the memo, "until": when the latest mark it knows was made}."""
    try:
        data = json.loads(db.get_setting(SettingKey.TASTE_MEMO) or "{}")
    except ValueError:
        data = {}
    return {"text": str(data.get("text") or ""), "until": str(data.get("until") or "")}


# ---------- scoring ----------

class Ranker:
    """Scores news with a learning filter system."""

    def __init__(self, llm: LLMService) -> None:
        self.llm = llm

    async def check(self, system_id: str) -> None:
        """Fail before the channels are read if the model the system needs is not there."""
        if system_id in FilterSystem.EMBEDDING:
            await self.llm.embed(["-"])
        else:
            await self.llm.current_model()

    async def score(
        self, system_id: str, news: list[News], profile: str | None, done: Callable[[int], None] = lambda n: None,
    ) -> list[Score]:
        """A score for each news, in the same order; `done(n)` is called as n more news are ready."""
        if not news:
            return []
        if system_id == FilterSystem.EDITOR:
            return await self._rate(news, profile, done)
        examples, texts = await self._examples(system_id)
        vectors = _unit(await self.llm.embed([item.text for item in news]))
        if system_id == FilterSystem.SIMILAR:
            scores = await asyncio.to_thread(ranking.similar, vectors, examples)
        else:
            scores = await asyncio.to_thread(ranking.learned, vectors, [item.channel for item in news], examples)
        done(len(news))
        return [_explained(score, examples, texts) for score in scores]

    async def _examples(self, system_id: str) -> tuple[ranking.Examples, list[str]]:
        """The system's marks, the topics from "About me" and COMMON_DISLIKES, with the text of each."""
        rows = db.query(
            "SELECT id, channel, text, mark, vector, vector_model FROM taste_marks "
            "WHERE system = ? ORDER BY updated_at DESC, id DESC LIMIT ?",
            (system_id, MAX_EXAMPLES),
        )
        model = settings.embedding_model
        fresh = [row for row in rows if row["vector"] is None or row["vector_model"] != model]
        if fresh:
            for row, vector in zip(fresh, _unit(await self.llm.embed([row["text"] for row in fresh]))):
                row["vector"] = vector.astype(np.float32).tobytes()
            with db.transaction() as conn:
                conn.executemany(
                    "UPDATE taste_marks SET vector = ?, vector_model = ? WHERE id = ?",
                    [(row["vector"], model, row["id"]) for row in fresh],
                )
        liked, disliked = user_info.taste_hints()
        disliked += COMMON_DISLIKES
        hints = liked + disliked
        parts = [np.frombuffer(row["vector"], dtype=np.float32).astype(float)[None, :] for row in rows]
        parts.append(_unit(await self.llm.embed(hints)))
        examples = ranking.Examples(
            vectors=np.vstack(parts),
            liked=np.array([float(row["mark"] != Mark.DISLIKED) for row in rows] + [1.0] * len(liked) + [0.0] * len(disliked)),
            weights=np.array([MARK_WEIGHTS[row["mark"]] for row in rows] + [HINT_WEIGHT] * len(hints)),
            sources=[row["channel"] for row in rows] + [""] * len(hints),
        )
        return examples, [row["text"] for row in rows] + hints

    async def _rate(self, news: list[News], profile: str | None, done: Callable[[int], None]) -> list[Score]:
        text = await self._updated_memo()
        recent = {
            "disliked": self._recent((Mark.DISLIKED,), RECENT_DISLIKED),
            "liked": self._recent(Mark.POSITIVE, RECENT_LIKED),
        }
        slots = asyncio.Semaphore(settings.llm_concurrency)
        failures: list[LLMError] = []

        async def rate(batch: list[int]) -> dict[int, tuple[float, str]]:
            async with slots:
                entries = [{"id": i, "channel": news[i].channel, "text": news[i].text} for i in batch]
                try:
                    rated = await self.llm.rate_news(entries, profile, text, recent)
                    missed = [entry for entry in entries if entry["id"] not in rated]
                    if missed and rated:
                        rated |= await self.llm.rate_news(missed, profile, text, recent)
                except LLMError as e:
                    log.warning("%s news not rated: %s", len(batch), e)
                    failures.append(e)
                    rated = {}
                done(len(batch))
                return rated

        batches = [list(range(i, min(i + RATE_BATCH, len(news)))) for i in range(0, len(news), RATE_BATCH)]
        rated: dict[int, tuple[float, str]] = {}
        for part in await asyncio.gather(*(rate(batch) for batch in batches)):
            rated |= part
        if not rated and failures:
            raise failures[0]
        scores = []
        for i in range(len(news)):
            if i in rated:
                value, why = rated[i]
                # The AI doesn't tell how sure it is: a score in the middle means it can't decide.
                scores.append(Score(value, 1 - abs(2 * value - 1), reason=why))
            else:
                scores.append(Score(ranking.NEUTRAL, 1.0, reason=t("taste.not_rated")))
        return scores

    @staticmethod
    def _recent(marks: tuple[str, ...], limit: int) -> list[str]:
        rows = db.query(
            f"SELECT channel, text FROM taste_marks WHERE system = ? AND mark IN ({','.join('?' * len(marks))}) "
            "ORDER BY updated_at DESC, id DESC LIMIT ?",
            (FilterSystem.EDITOR, *marks, limit),
        )
        return [f"[{row['channel']}] {short(row['text'])}" for row in rows]

    async def _updated_memo(self) -> str:
        """The memo, rewritten first if there are enough new marks. If the AI fails, the old one is used."""
        current = memo()
        rows = db.query(
            "SELECT channel, text, mark, updated_at FROM taste_marks WHERE system = ? AND updated_at > ? "
            "ORDER BY updated_at, id",
            (FilterSystem.EDITOR, current["until"]),
        )
        if sum(row["mark"] in Mark.EXPLICIT for row in rows) < MEMO_MIN_MARKS:
            return current["text"]
        for start in range(0, len(rows), MEMO_BATCH):
            part = rows[start:start + MEMO_BATCH]
            groups = {
                "disliked": (Mark.DISLIKED,), "liked": Mark.POSITIVE, "read": (Mark.SEEN,),
            }
            marks = {
                name: [f"[{row['channel']}] {short(row['text'])}" for row in part if row["mark"] in kinds]
                for name, kinds in groups.items()
            }
            try:
                text = await self.llm.taste_memo(current["text"], marks)
            except LLMError as e:
                log.warning("taste memo not updated: %s", e)
                break
            current = {"text": text, "until": part[-1]["updated_at"]}
            db.set_setting(SettingKey.TASTE_MEMO, json.dumps(current, ensure_ascii=False))
        return current["text"]


def _unit(vectors: list[list[float]]) -> np.ndarray:
    matrix = np.array(vectors, dtype=float)
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)


def _explained(score: Score, examples: ranking.Examples, texts: list[str]) -> Score:
    """The score with its reason in words: the marked news it was compared to."""
    if score.example is None:
        return score
    key = "taste.like_liked" if examples.liked[score.example] else "taste.like_disliked"
    return Score(score.value, score.doubt, score.example, t(key, text=short(texts[score.example], 90)))
