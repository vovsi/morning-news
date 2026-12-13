"""Digest of a period: the main shifts of the chosen days from the news archive and their impact on IT.

The period's news do not fit into one request: they go to the AI in parts (each part gives notes on its
significant events), then the notes of all parts give the shifts. Runs in the background; the UI polls
the state. The result is saved to archive.trend_reports.

Days of the period with no news in the archive are read from the channels first and archived for good.
"""
import asyncio
import json
import logging
import math
import re
from datetime import date, datetime, time, timedelta
from typing import Any

from . import archive, db
from .profile import user_profile
from .config import settings
from .db import ChannelState, TrendQuery
from .dedup import stems
from .digest import day_start, group_posts
from .i18n import get_lang, t
from .llm import LLMContextOverflow, LLMError, LLMService, _prompts
from .telegram import Post, TelegramError, TelegramService, post_link

log = logging.getLogger("morning-news.weekly")

SPACES_RE = re.compile(r"\s+")
# Shorter news are reactions, captions and the like: nothing to analyze.
MIN_NEWS_CHARS = 40


class WeeklyError(Exception):
    pass


class WeeklyNothingNew(WeeklyError):
    """No news or nothing significant for the period: not a failure."""


def week_bounds(now: datetime | None = None) -> tuple[date, date]:
    """Monday of the current week in the app's timezone, and today: the default period."""
    today = (now or datetime.now(settings.timezone)).date()
    return today - timedelta(days=today.weekday()), today


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), settings.timezone)


def period_bounds(date_from: date, date_to: date, now: datetime | None = None) -> tuple[datetime, datetime]:
    """00:00 of the first day and the end of the last day (now, if it is today), in the app's timezone."""
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    now = now or datetime.now(settings.timezone)
    return _midnight(date_from), min(_midnight(date_to + timedelta(days=1)), now)


def missing_days(date_from: date, date_to: date) -> list[date]:
    """Days of the period (up to today) with no news in the archive."""
    have = archive.news_days()
    last = min(date_to, datetime.now(settings.timezone).date())
    days = [date_from + timedelta(days=n) for n in range((last - date_from).days + 1)]
    return [day for day in days if not have.get(day.isoformat())]


def day_runs(days: list[date]) -> list[tuple[date, date]]:
    """Consecutive days joined into (first, last) runs: each run is read from the channels at once."""
    runs: list[tuple[date, date]] = []
    for day in sorted(days):
        if runs and day == runs[-1][1] + timedelta(days=1):
            runs[-1] = (runs[-1][0], day)
        else:
            runs.append((day, day))
    return runs


def _entries(since: datetime, until: datetime) -> tuple[list[str], list[int]]:
    """The period's unique news as prompt entries, in posting order, and their archive ids.

    Each entry is numbered (#1, #2…): the AI cites the numbers, `ids[n - 1]` is the news of #n.
    """
    p = _prompts()
    sources = {row["id"]: row["title"] for row in db.query("SELECT id, title FROM archive.sources")}
    entries, ids = [], []
    for row in archive.iter_texts(since, until, unique=True):
        text = SPACES_RE.sub(" ", row["text"] or "").strip()
        if len(text) < MIN_NEWS_CHARS:
            continue
        posted = datetime.fromtimestamp(row["posted_at"], settings.timezone).strftime("%d.%m")
        head = p["weekly_entry"].format(ref=len(ids) + 1, date=posted, channel=sources.get(row["source_id"], "?"))
        entries.append(f"{head}: {text[:settings.weekly_news_chars]}")
        ids.append(row["id"])
    return entries, ids


def _cite_news(result: dict, ids: list[int]) -> dict:
    """The news numbers of each fact (#n) turned into archive ids (`fact_news`); numbers out of range are dropped."""
    for shift in result["shifts"]:
        shift["fact_news"] = [
            [ids[ref - 1] for ref in refs if 1 <= ref <= len(ids)] for refs in shift.pop("fact_refs", [])
        ]
    return result


def _parts(entries: list[str], limit: int) -> list[list[str]]:
    """Consecutive entries grouped so that each group has at most `limit` characters (at least one entry)."""
    parts: list[list[str]] = []
    size = 0
    for entry in entries:
        if not parts or size + len(entry) > limit:
            parts.append([])
            size = 0
        parts[-1].append(entry)
        size += len(entry) + 2
    return parts


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, settings.timezone).date().isoformat()


def _last_day(period_to: int) -> str:
    """The last day a digest covers: its end is exclusive (midnight after it, or the moment it was built)."""
    return _day(period_to - 1)


def latest_report(date_from: date, date_to: date) -> dict[str, Any] | None:
    """The last saved digest of the period from `date_from` to `date_to` inclusive, in the UI language."""
    rows = db.query(
        "SELECT * FROM archive.trend_reports WHERE query = ? AND period_from = ? AND period_to > ? "
        "AND period_to <= ? ORDER BY id DESC",
        (TrendQuery.WEEKLY, int(_midnight(date_from).timestamp()), int(_midnight(date_to).timestamp()),
         int(_midnight(date_to + timedelta(days=1)).timestamp())),
    )
    for row in rows:
        report = json.loads(row["report"])
        if report.get("lang") == get_lang():
            return {
                "shifts": report["shifts"], "noise": report.get("noise", ""), "news_count": row["news_count"],
                "period_from": row["period_from"], "period_to": row["period_to"],
                "created_at": row["created_at"], "model": row["model"],
            }
    return None


def saved_periods(limit: int = 20) -> list[dict[str, Any]]:
    """Periods with a saved digest in the UI language, the last built first."""
    rows = db.query(
        "SELECT period_from, period_to, news_count, report, created_at FROM archive.trend_reports "
        "WHERE query = ? ORDER BY id DESC",
        (TrendQuery.WEEKLY,),
    )
    periods: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        report = json.loads(row["report"])
        key = (_day(row["period_from"]), _last_day(row["period_to"]))
        if report.get("lang") != get_lang() or key in periods:
            continue
        periods[key] = {
            "date_from": key[0], "date_to": key[1], "shifts": len(report.get("shifts", [])),
            "news_count": row["news_count"], "created_at": row["created_at"],
        }
        if len(periods) == limit:
            break
    return list(periods.values())


# The news behind a fact of a digest: most of the fact's words, weighted by rarity, are found in the news.
FACT_MIN_SHARE = 0.45
FACT_MIN_COMMON = 2
FACT_NEWS_LIMIT = 3


def news_by_ids(ids: list[int]) -> list[dict[str, Any]]:
    """Archived news for the window of a fact, in the given order: text, channel, link, copies in other channels."""
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    found = db.query(
        "SELECT n.id, n.message_id, n.posted_at, news_text(n.text_z) AS text, "
        "s.tg_id, s.username, s.title, c.avatar FROM archive.news n "
        "JOIN archive.sources s ON s.id = n.source_id LEFT JOIN channels c ON c.tg_id = s.tg_id "
        f"WHERE n.id IN ({marks})",
        tuple(ids),
    )
    copies = db.query(
        "SELECT n.dup_of, n.message_id, s.tg_id, s.username, s.title FROM archive.news n "
        f"JOIN archive.sources s ON s.id = n.source_id WHERE n.dup_of IN ({marks}) ORDER BY n.posted_at",
        tuple(ids),
    )
    by_id = {row["id"]: row for row in found}
    result = []
    for news_id in dict.fromkeys(ids):
        row = by_id.get(news_id)
        if not row:
            continue
        also_in = [
            {"channel": c["title"], "link": post_link(c, c["message_id"])}
            for c in copies if c["dup_of"] == news_id and c["tg_id"] != row["tg_id"]
        ]
        result.append({
            "id": news_id, "posted_at": row["posted_at"], "text": row["text"],
            "channel_title": row["title"], "channel_username": row["username"], "channel_avatar": row["avatar"],
            "link": post_link(row, row["message_id"]), "also_in": also_in,
        })
    return result


def fact_news(fact: str, period_from: int, period_to: int, context: str = "") -> list[dict[str, Any]]:
    """The period's archived news that best match a fact (the shift's title in `context` breaks ties).

    A word's weight is its rarity among the period's news (IDF): "for", "without" and the like barely count.
    """
    words = set(stems(fact))
    if not words:
        return []
    context_words = set(stems(context)) - words
    since = datetime.fromtimestamp(period_from, settings.timezone)
    until = datetime.fromtimestamp(period_to, settings.timezone)
    rows = [(row, set(stems(row["text"]))) for row in archive.iter_texts(since, until, unique=True)]
    frequency: dict[str, int] = {}
    for _, news_words in rows:
        for word in news_words & words:
            frequency[word] = frequency.get(word, 0) + 1
    weight = {word: math.log((len(rows) + 1) / (frequency.get(word, 0) + 1)) + 1 for word in words}
    total = sum(weight.values())
    scored = []
    for row, news_words in rows:
        common = words & news_words
        share = sum(weight[word] for word in common) / total
        if len(common) >= min(FACT_MIN_COMMON, len(words)) and share >= FACT_MIN_SHARE:
            scored.append((round(share, 2), len(context_words & news_words), row["views"] or 0, row["id"]))
    scored.sort(reverse=True)
    return news_by_ids([s[3] for s in scored[:FACT_NEWS_LIMIT]])


class WeeklyRunner:
    def __init__(self, llm: LLMService, telegram: TelegramService) -> None:
        self.llm = llm
        self.telegram = telegram
        self.running = False
        self.loading = False  # reading the channels for days missing in the archive
        self.missing = 0      # such days in the period being built
        self.done = 0
        self.total = 0
        self.error: str | None = None
        self.nothing_new = False  # the last build ended with nothing to report (the reason is in `error`)
        self.date_from: date | None = None
        self.date_to: date | None = None
        self._task: asyncio.Task | None = None

    def state(self) -> dict[str, Any]:
        return {
            "running": self.running, "done": self.done, "total": self.total, "error": self.error,
            "nothing_new": self.nothing_new, "loading": self.loading, "missing": self.missing,
            "building": {"date_from": self.date_from.isoformat(), "date_to": self.date_to.isoformat()}
            if self.date_from and self.date_to else None,
        }

    async def start(self, date_from: date, date_to: date) -> None:
        if self.running:
            raise WeeklyError(t("weekly.running"))
        if date_from > date_to:
            date_from, date_to = date_to, date_from
        if date_from > datetime.now(settings.timezone).date():
            raise WeeklyError(t("weekly.future"))
        missing = missing_days(date_from, date_to)
        if missing:
            await self.telegram.authorized_client()  # fail fast: the missing days come from Telegram
        self.running, self.loading, self.missing = True, bool(missing), len(missing)
        self.done, self.total, self.error, self.nothing_new = 0, 0, None, False
        self.date_from, self.date_to = date_from, date_to
        # The task inherits the request's language (context variable).
        self._task = asyncio.create_task(self._run(date_from, date_to, missing))

    async def _load(self, days: list[date]) -> None:
        """Read the enabled channels for the missing days and archive their posts (they stay there for good)."""
        channels = db.query("SELECT * FROM channels WHERE enabled = ? ORDER BY title", (ChannelState.ENABLED,))
        if not channels:
            raise WeeklyError(t("digest.no_channels"))
        now = datetime.now(settings.timezone)
        slots = asyncio.Semaphore(settings.tg_concurrency)
        for first, last in day_runs(days):
            since, until = day_start(first), min(day_start(last + timedelta(days=1)), now)
            posts: list[Post] = []
            failed: list[str] = []

            async def fetch(channel: dict) -> None:
                async with slots:
                    try:
                        posts.extend(await self.telegram.fetch_posts(channel, since, until))
                    except Exception as e:  # noqa: BLE001 — one channel must not stop the others
                        log.warning("fetch failed for %s: %s", channel["title"], e)
                        failed.append(f"{channel['title']}: {e}")

            await asyncio.gather(*(fetch(channel) for channel in channels))
            if len(failed) == len(channels):
                raise TelegramError("; ".join(failed))
            posts.sort(key=lambda p: p.posted_at)
            added = archive.save(await group_posts(posts))
            log.info("archived %s new of %s posts for %s — %s", added, len(posts), first, last)

    async def _run(self, date_from: date, date_to: date, missing: list[date]) -> None:
        try:
            if missing:
                await self._load(missing)
                self.loading = False
            since, until = period_bounds(date_from, date_to)
            entries, ids = _entries(since, until)
            if not entries:
                raise WeeklyNothingNew(t("weekly.no_news"))
            parts = _parts(entries, settings.weekly_part_chars)
            news_count = len(entries)
            self.total = len(parts) + 1
            slots = asyncio.Semaphore(settings.llm_concurrency)
            # The questionnaire: events and shifts that concern the user are kept even if minor for IT.
            profile = user_profile()

            async def notes_of(part: list[str]) -> str:
                async with slots:
                    notes = await self.llm.weekly_notes(part, profile)
                self.done += 1
                return notes

            notes = [n for n in await asyncio.gather(*(notes_of(part) for part in parts)) if n]
            if not notes:
                raise WeeklyNothingNew(t("weekly.no_events"))
            result = _cite_news(await self._shifts(notes, slots, profile), ids)
            self.done += 1
            report = {"lang": get_lang(), **result}
            db.execute(
                "INSERT INTO archive.trend_reports(sphere, query, period_from, period_to, news_count, report, "
                "model, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (None, TrendQuery.WEEKLY, int(since.timestamp()), int(until.timestamp()), news_count,
                 json.dumps(report, ensure_ascii=False), await self.llm.current_model(),
                 int(datetime.now().timestamp())),
            )
        except WeeklyNothingNew as e:
            self.error, self.nothing_new = str(e), True
        except (LLMError, WeeklyError, TelegramError) as e:
            self.error = str(e)
        except Exception as e:  # noqa: BLE001 — the UI must learn that the run is over
            log.exception("digest of a period failed")
            self.error = repr(e)
        finally:
            self.running = self.loading = False

    async def _shifts(self, notes: list[str], slots: asyncio.Semaphore, profile: str | None) -> dict:
        """The shifts from all notes; notes too long for one request are condensed in parts first."""
        while True:
            try:
                return await self.llm.weekly_shifts("\n".join(notes), profile)
            except LLMContextOverflow:
                if len(notes) == 1:
                    raise
                log.info("context overflow, condensing %s weekly notes", len(notes))
                parts = _parts(notes, settings.weekly_part_chars)
                if len(parts) == len(notes):  # every note fills a part: halve the number instead
                    parts = [notes[i:i + 2] for i in range(0, len(notes), 2)]
                self.total += len(parts)

                async def condense(part: list[str]) -> str:
                    async with slots:
                        condensed = await self.llm.weekly_notes(part, profile)
                    self.done += 1
                    return condensed

                notes = [n for n in await asyncio.gather(*(condense(part) for part in parts)) if n]
                if not notes:
                    raise WeeklyNothingNew(t("weekly.no_events"))
