"""Weekly digest: the 3 main shifts of the current week from the news archive and their impact on IT.

The week's news do not fit into one request: they go to the AI in parts (each part gives notes on its
significant events), then the notes of all parts give the shifts. Runs in the background; the UI polls
the state. The result is saved to archive.trend_reports.
"""
import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from . import archive, db
from .config import settings
from .db import SettingKey, TrendQuery
from .i18n import get_lang, t
from .llm import LLMContextOverflow, LLMError, LLMService, _prompts

log = logging.getLogger("morning-news.weekly")

SPACES_RE = re.compile(r"\s+")
# Shorter news are reactions, captions and the like: nothing to analyze.
MIN_NEWS_CHARS = 40


class WeeklyError(Exception):
    pass


def week_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Monday 00:00 of the current week in the app's timezone, and now."""
    now = now or datetime.now(settings.timezone)
    start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, now


def _entries(since: datetime, until: datetime) -> list[str]:
    """The week's unique news as prompt entries, in posting order."""
    p = _prompts()
    sources = {row["id"]: row["title"] for row in db.query("SELECT id, title FROM archive.sources")}
    entries = []
    for row in archive.iter_texts(since, until, unique=True):
        text = SPACES_RE.sub(" ", row["text"] or "").strip()
        if len(text) < MIN_NEWS_CHARS:
            continue
        posted = datetime.fromtimestamp(row["posted_at"], settings.timezone).strftime("%d.%m")
        head = p["weekly_entry"].format(date=posted, channel=sources.get(row["source_id"], "?"))
        entries.append(f"{head}: {text[:settings.weekly_news_chars]}")
    return entries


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


def latest_report(since: datetime) -> dict[str, Any] | None:
    """The last saved weekly digest of the week starting at `since`, in the UI language."""
    rows = db.query(
        "SELECT * FROM archive.trend_reports WHERE query = ? AND period_from = ? ORDER BY id DESC",
        (TrendQuery.WEEKLY, int(since.timestamp())),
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


class WeeklyRunner:
    def __init__(self, llm: LLMService) -> None:
        self.llm = llm
        self.running = False
        self.done = 0
        self.total = 0
        self.error: str | None = None
        self._task: asyncio.Task | None = None

    def state(self) -> dict[str, Any]:
        return {"running": self.running, "done": self.done, "total": self.total, "error": self.error}

    def start(self) -> None:
        if self.running:
            raise WeeklyError(t("weekly.running"))
        since, until = week_bounds()
        entries = _entries(since, until)
        if not entries:
            raise WeeklyError(t("weekly.no_news"))
        parts = _parts(entries, settings.weekly_part_chars)
        self.running, self.done, self.total, self.error = True, 0, len(parts) + 1, None
        # The task inherits the request's language (context variable).
        self._task = asyncio.create_task(self._run(since, until, len(entries), parts))

    async def _run(self, since: datetime, until: datetime, news_count: int, parts: list[list[str]]) -> None:
        try:
            slots = asyncio.Semaphore(settings.llm_concurrency)

            async def notes_of(part: list[str]) -> str:
                async with slots:
                    notes = await self.llm.weekly_notes(part)
                self.done += 1
                return notes

            notes = [n for n in await asyncio.gather(*(notes_of(part) for part in parts)) if n]
            if not notes:
                raise WeeklyError(t("weekly.no_events"))
            result = await self._shifts(notes, slots)
            self.done += 1
            report = {"lang": get_lang(), **result}
            db.execute(
                "INSERT INTO archive.trend_reports(sphere, query, period_from, period_to, news_count, report, "
                "model, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (None, TrendQuery.WEEKLY, int(since.timestamp()), int(until.timestamp()), news_count,
                 json.dumps(report, ensure_ascii=False), await self.llm.current_model(),
                 int(datetime.now().timestamp())),
            )
        except (LLMError, WeeklyError) as e:
            self.error = str(e)
        except Exception as e:  # noqa: BLE001 — the UI must learn that the run is over
            log.exception("weekly digest failed")
            self.error = repr(e)
        finally:
            self.running = False

    async def _shifts(self, notes: list[str], slots: asyncio.Semaphore) -> dict:
        """The shifts from all notes; notes too long for one request are condensed in parts first."""
        while True:
            try:
                return await self.llm.weekly_shifts("\n".join(notes), db.get_setting(SettingKey.PROFILE))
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
                        condensed = await self.llm.weekly_notes(part)
                    self.done += 1
                    return condensed

                notes = [n for n in await asyncio.gather(*(condense(part) for part in parts)) if n]
                if not notes:
                    raise WeeklyError(t("weekly.no_events"))
