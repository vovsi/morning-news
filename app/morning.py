"""Morning run: the chosen steps one after another, once a day — feed "Get news", the digest of a period,
outages "Analyze", talks "Build" and watch "Find out".

Started by the Mac agent (mac/) when the Mac is unlocked in the morning. While it runs, a short
progress file (data/morning_progress.json) is rewritten every second for other apps to show.
"""
import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any

import httpx

from . import db, outages, watch, weekly
from .config import settings
from .chats import Phase as ChatsPhase
from .db import ChannelState, DigestStatus, MorningEnabled, SettingKey
from .digest import Phase as DigestPhase
from .i18n import get_lang, set_lang, t
from .llm import LLMError
from .profile import address
from .telegram import TelegramError

log = logging.getLogger("morning-news.morning")

# How often a running step is looked at and the progress file is rewritten, seconds.
POLL_SECONDS = 1.0
# Share of a step taken by reading Telegram; the rest is the AI work.
READ_SHARE = 0.1
# The progress webhook must never hold up the run.
WEBHOOK_TIMEOUT = 3.0


class Step:
    DIGEST = "digest"    # the feed: news since the last fetch
    WEEKLY = "weekly"    # the digest of a period (WeeklyPeriod)
    OUTAGES = "outages"
    CHATS = "chats"
    WATCH = "watch"
    ALL = (DIGEST, WEEKLY, OUTAGES, CHATS, WATCH)  # the order they run in
    DEFAULT = (DIGEST, OUTAGES, CHATS)


class WeeklyPeriod:
    """Period of the morning digest; N days are full days up to yesterday."""
    YESTERDAY = "yesterday"
    SINCE_YESTERDAY = "since_yesterday"  # yesterday and today up to now
    DAYS_3 = "3d"
    DAYS_7 = "7d"
    DAYS_30 = "30d"
    THIS_WEEK = "this_week"  # Monday to today
    LAST_WEEK = "last_week"  # Monday to Sunday of the previous week
    ALL = (YESTERDAY, SINCE_YESTERDAY, DAYS_3, DAYS_7, DAYS_30, THIS_WEEK, LAST_WEEK)
    DEFAULT = DAYS_7


DAYS_BACK = {WeeklyPeriod.YESTERDAY: 1, WeeklyPeriod.DAYS_3: 3, WeeklyPeriod.DAYS_7: 7, WeeklyPeriod.DAYS_30: 30}


class WeeklyPhase:
    LOADING = "loading"    # reading the channels for days missing in the archive
    BUILDING = "building"  # the AI work


class StepStatus:
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"   # nothing set up for it (no channels, no address…)


class RunStatus:
    IDLE = "idle"         # never ran since the container started
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"     # finished, but some step failed


class StartResult:
    STARTED = "started"
    DISABLED = "disabled"      # turned off in Settings
    RUNNING = "running"        # already running
    DONE_TODAY = "done_today"  # already ran today
    TOO_EARLY = "too_early"    # before MORNING_FROM
    NO_STEPS = "no_steps"      # no step chosen
    NOT_READY = "not_ready"    # Telegram or LM Studio is not reachable yet (right after wake): try again later


class SkipStep(Exception):
    pass


class NothingNew(Exception):
    """The step ran fine but found nothing for the period: done, with the reason as a note."""


def local_now() -> datetime:
    return datetime.now(settings.timezone)


def enabled() -> bool:
    return db.get_setting(SettingKey.MORNING_ENABLED) == MorningEnabled.ON


def start_time() -> dtime:
    """Not before this local time: Settings, else the MORNING_FROM env."""
    try:
        return dtime.fromisoformat(db.get_setting(SettingKey.MORNING_FROM) or "")
    except ValueError:
        return settings.morning_from


def selected_steps() -> list[str]:
    """The chosen steps in the order they run."""
    value = db.get_setting(SettingKey.MORNING_STEPS)
    chosen = Step.DEFAULT if value is None else value.split(",")
    return [name for name in Step.ALL if name in chosen]


def weekly_period() -> str:
    value = db.get_setting(SettingKey.MORNING_WEEKLY_PERIOD)
    return value if value in WeeklyPeriod.ALL else WeeklyPeriod.DEFAULT


def period_dates(period: str, today: date) -> tuple[date, date]:
    """First and last day (inclusive) of the morning digest's period."""
    if period in DAYS_BACK:
        return today - timedelta(days=DAYS_BACK[period]), today - timedelta(days=1)
    if period == WeeklyPeriod.SINCE_YESTERDAY:
        return today - timedelta(days=1), today
    monday = today - timedelta(days=today.weekday())
    if period == WeeklyPeriod.LAST_WEEK:
        return monday - timedelta(days=7), monday - timedelta(days=1)
    return monday, today


def save_settings(
    is_enabled: bool, at: str, steps: list[str] | None = None, period: str | None = None,
) -> None:
    """`at` is HH:MM; `steps` and `period` unset = kept. The current UI language is kept: the AI answers in it.

    ValueError with a message for the user on bad input; nothing is saved then.
    """
    try:
        value = dtime.fromisoformat(at)
    except ValueError as e:
        raise ValueError(t("morning.bad_time")) from e
    if steps is not None:
        unknown = [name for name in steps if name not in Step.ALL]
        if unknown:
            raise ValueError(t("morning.bad_step", name=unknown[0]))
        if not steps:
            raise ValueError(t("morning.no_steps"))
    if period is not None and period not in WeeklyPeriod.ALL:
        raise ValueError(t("morning.bad_period", name=period))
    db.set_setting(SettingKey.MORNING_ENABLED, MorningEnabled.ON if is_enabled else None)
    db.set_setting(SettingKey.MORNING_FROM, value.strftime("%H:%M"))
    db.set_setting(SettingKey.MORNING_LANG, get_lang())
    if steps is not None:
        db.set_setting(SettingKey.MORNING_STEPS, ",".join(name for name in Step.ALL if name in steps))
    if period is not None:
        db.set_setting(SettingKey.MORNING_WEEKLY_PERIOD, period)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


@dataclass
class StepProgress:
    name: str
    status: str = StepStatus.PENDING
    phase: str | None = None
    total: int = 0
    processed: int = 0
    # Part of the step done, 0–1: reading and the AI work weigh differently.
    fraction: float = 0.0
    speed_per_min: float | None = None
    eta_sec: int | None = None
    error: str | None = None
    # Not an error: why a done step has nothing to show (e.g. no new chat messages).
    note: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    _phase_started: float = 0.0
    _phase_processed: int = 0

    def update(self, phase: str | None, total: int, processed: int, fraction: float) -> None:
        """New counters of the running step; speed and ETA are counted within the current phase."""
        now = time.monotonic()
        if phase != self.phase:
            self.phase, self._phase_started, self._phase_processed = phase, now, processed
        self.total, self.processed = total, processed
        self.fraction = max(self.fraction, min(1.0, fraction))
        done = processed - self._phase_processed
        elapsed = now - self._phase_started
        if done > 0 and elapsed > 0:
            self.speed_per_min = round(done / elapsed * 60, 1)
            self.eta_sec = round(max(0, total - processed) / (done / elapsed))
        else:
            self.speed_per_min = self.eta_sec = None

    def view(self) -> dict[str, Any]:
        return {
            "name": self.name, "status": self.status, "phase": self.phase,
            "total": self.total, "processed": self.processed,
            "speed_per_min": self.speed_per_min, "eta_sec": self.eta_sec, "error": self.error,
            "note": self.note, "started_at": _iso(self.started_at), "finished_at": _iso(self.finished_at),
        }


@dataclass
class MorningProgress:
    status: str = RunStatus.IDLE
    started_at: datetime | None = None
    finished_at: datetime | None = None
    steps: list[StepProgress] = field(default_factory=list)
    news: dict[str, int] = field(default_factory=lambda: {"collected": 0, "duplicates": 0, "shown": 0, "hidden": 0})

    def snapshot(self) -> dict[str, Any]:
        now = local_now()
        current = next((s for s in self.steps if s.status == StepStatus.RUNNING), None)
        last = current or next((s for s in reversed(self.steps) if s.status != StepStatus.PENDING), None)
        done = sum(1 for s in self.steps if s.status in (StepStatus.DONE, StepStatus.FAILED, StepStatus.SKIPPED))
        percent = 0.0
        if self.steps:
            percent = 100.0 if self.status in (RunStatus.DONE, RunStatus.FAILED) else \
                (done + (current.fraction if current else 0)) / len(self.steps) * 100
        end = self.finished_at or now
        return {
            "status": self.status,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "updated_at": _iso(now),
            "elapsed_sec": round((end - self.started_at).total_seconds()) if self.started_at else 0,
            "percent": round(percent, 1),
            "step": current.name if current else None,
            "step_number": self.steps.index(current) + 1 if current else None,
            "steps_total": len(self.steps),
            "phase": current.phase if current else None,
            # Counters of the running step (after the run: of the last one).
            "total": last.total if last else 0,
            "processed": last.processed if last else 0,
            "speed_per_min": current.speed_per_min if current else None,
            "eta_sec": current.eta_sec if current else None,
            "news": dict(self.news),
            "steps": [s.view() for s in self.steps],
        }


async def notify_started() -> None:
    """POST to PROGRESS_WEBHOOK_URL: a run has started, read the progress file. A failure is only logged."""
    url = settings.progress_webhook_url
    if not url:
        return
    try:
        async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT) as client:
            r = await client.post(url, json={"event": "started", "started_at": _iso(local_now())})
            r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("progress webhook %s failed: %s", url, e)


def progress_path():
    return settings.data_dir / "morning_progress.json"


def write_progress(snapshot: dict[str, Any]) -> None:
    """Atomic: a reader never sees a half-written file."""
    path = progress_path()
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.warning("progress file not written: %s", e)


class MorningRunner:
    def __init__(self, digest_runner, weekly_runner, chats_runner, watch_runner, telegram, llm) -> None:
        self.digest = digest_runner
        self.weekly = weekly_runner
        self.chats = chats_runner
        self.watch = watch_runner
        self.telegram = telegram
        self.llm = llm
        self.progress = MorningProgress()
        self.agent_seen_at: datetime | None = None  # the Mac agent asked to run
        self._task: asyncio.Task | None = None
        self._webhook: asyncio.Task | None = None  # kept so it is not garbage-collected mid-call

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def state(self) -> dict[str, Any]:
        return {
            **self.progress.snapshot(),
            "enabled": enabled(),
            "time": start_time().strftime("%H:%M"),
            "selected_steps": selected_steps(),
            "weekly_period": weekly_period(),
            "last_run_day": db.get_setting(SettingKey.MORNING_LAST_RUN),
            "agent_seen_at": _iso(self.agent_seen_at),
        }

    async def start(self, force: bool = False) -> tuple[str, str | None]:
        """(result, detail). Without `force` (the Mac agent): when turned on, once a day, not before the set time."""
        if self.running:
            return StartResult.RUNNING, None
        now = local_now()
        if not force:
            self.agent_seen_at = now
            if not enabled():
                return StartResult.DISABLED, None
            if db.get_setting(SettingKey.MORNING_LAST_RUN) == now.date().isoformat():
                return StartResult.DONE_TODAY, None
            if now.time() < start_time():
                return StartResult.TOO_EARLY, start_time().strftime("%H:%M")
            # The agent knows no UI language: the one saved with the settings.
            set_lang(db.get_setting(SettingKey.MORNING_LANG))
        try:
            # Right after wake the Telegram connection and LM Studio may not be back yet.
            await self.telegram.authorized_client()
            await self.llm.models()
        except (TelegramError, LLMError) as e:
            return StartResult.NOT_READY, str(e)
        steps = selected_steps()
        if not steps:
            return StartResult.NO_STEPS, None
        self.progress = MorningProgress(
            status=RunStatus.RUNNING, started_at=now, steps=[StepProgress(name) for name in steps],
        )
        write_progress(self.progress.snapshot())
        # The task inherits the request's language (context variable): the AI answers in it.
        self._task = asyncio.create_task(self._run())
        self._webhook = asyncio.create_task(notify_started())
        return StartResult.STARTED, None

    async def cancel(self) -> None:
        if self.running:
            self._task.cancel()

    async def _run(self) -> None:
        jobs = {
            Step.DIGEST: self._digest, Step.WEEKLY: self._weekly, Step.OUTAGES: self._outages, Step.CHATS: self._chats,
            Step.WATCH: self._watch,
        }
        writer = asyncio.create_task(self._write_loop())
        try:
            for step in self.progress.steps:
                step.status, step.started_at = StepStatus.RUNNING, local_now()
                write_progress(self.progress.snapshot())
                try:
                    await jobs[step.name](step)
                    step.status = StepStatus.DONE
                    step.processed = step.total  # the last counters may be missed by the poll
                except NothingNew as e:
                    step.status, step.note = StepStatus.DONE, str(e) or None
                except SkipStep as e:
                    step.status, step.error = StepStatus.SKIPPED, str(e) or None
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 — one step must not stop the others
                    log.exception("morning step %s failed", step.name)
                    step.status, step.error = StepStatus.FAILED, str(e)
                step.fraction, step.finished_at = 1.0, local_now()
                step.speed_per_min = step.eta_sec = None
            failed = any(s.status == StepStatus.FAILED for s in self.progress.steps)
            self.progress.status = RunStatus.FAILED if failed else RunStatus.DONE
            db.set_setting(SettingKey.MORNING_LAST_RUN, self.progress.started_at.date().isoformat())
        except asyncio.CancelledError:
            self.progress.status = RunStatus.FAILED
            raise
        finally:
            writer.cancel()
            self.progress.finished_at = local_now()
            write_progress(self.progress.snapshot())
            log.info("morning run %s", self.progress.status)

    async def _write_loop(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            write_progress(self.progress.snapshot())

    # ---------- steps ----------

    async def _digest(self, step: StepProgress) -> None:
        if not db.query_one("SELECT id FROM channels WHERE enabled = ? LIMIT 1", (ChannelState.ENABLED,)):
            raise SkipStep()
        if not self.digest.running:  # else a digest started by hand is waited for
            await self.digest.start(None)
        while True:
            snap = self.digest.state.snapshot()
            to_filter = max(0, snap["total"] - snap["duplicates"])
            if snap["phase"] == DigestPhase.FILTERING or not snap["running"]:
                total, processed = to_filter, snap["processed"]
                fraction = READ_SHARE + (1 - READ_SHARE) * (processed / total if total else 1)
            else:
                total, processed = snap["channels_total"], snap["channels_done"]
                fraction = READ_SHARE * (processed / total if total else 0)
            step.update(snap["phase"], total, processed, fraction)
            self.progress.news = {
                "collected": snap["total"], "duplicates": snap["duplicates"],
                "shown": snap["shown"], "hidden": snap["hidden"],
            }
            if not snap["running"]:
                break
            await asyncio.sleep(POLL_SECONDS)
        if snap["status"] != DigestStatus.DONE:
            raise RuntimeError(snap["error"] or snap["status"])

    async def _weekly(self, step: StepProgress) -> None:
        if not db.query_one("SELECT id FROM channels WHERE enabled = ? LIMIT 1", (ChannelState.ENABLED,)):
            raise SkipStep()
        if not self.weekly.running:  # else a digest started by hand is waited for
            await self.weekly.start(*period_dates(weekly_period(), local_now().date()))
        while True:
            state = self.weekly.state()
            if not state["running"]:
                break
            if state["loading"]:
                step.update(WeeklyPhase.LOADING, state["missing"], 0, 0)
            else:
                total, done = state["total"], state["done"]
                step.update(WeeklyPhase.BUILDING, total, done, READ_SHARE + (1 - READ_SHARE) * (done / total if total else 0))
            await asyncio.sleep(POLL_SECONDS)
        if state.get("nothing_new"):
            raise NothingNew(state["error"])
        if state["error"]:
            raise RuntimeError(state["error"])

    async def _outages(self, step: StepProgress) -> None:
        if not address() or not db.query_one("SELECT id FROM outage_channels LIMIT 1"):
            raise SkipStep()
        step.update("analyzing", 1, 0, 0)
        await outages.analyze(self.telegram, self.llm)
        step.update("analyzing", 1, 1, 1)

    async def _chats(self, step: StepProgress) -> None:
        if not db.query_one("SELECT id FROM chat_sources LIMIT 1"):
            raise SkipStep()
        if not self.chats.running:
            await self.chats.start(None)
        while True:
            state = self.chats.state()
            if not state["running"]:
                break
            total, done = state["total"], state["done"]
            part = done / total if total else 0
            fraction = {
                ChatsPhase.READING: READ_SHARE * part,
                ChatsPhase.MAP: READ_SHARE + (0.9 - READ_SHARE) * part,
                ChatsPhase.REDUCE: 0.9 + 0.1 * part,
            }.get(state["phase"], 0)
            step.update(state["phase"], total, done, fraction)
            await asyncio.sleep(POLL_SECONDS)
        if state.get("nothing_new"):
            raise NothingNew(state["error"])
        if state["error"]:
            raise RuntimeError(state["error"])

    async def _watch(self, step: StepProgress) -> None:
        known = watch.items()
        if not known:
            raise SkipStep()
        if not self.watch.running:  # else a check started by hand is waited for
            if all(item["finished"] for item in known):
                raise NothingNew(t("watch.all_finished"))
            if not self.watch.start():
                raise NothingNew(t("watch.checked_today"))
        checked = self.watch.state()["pending"]
        while True:
            state = self.watch.state()
            total, done = state["total"], state["done"]
            step.update("checking", total, done, done / total if total else 0)
            if not state["running"]:
                break
            await asyncio.sleep(POLL_SECONDS)
        errors = [item["error"] for item in watch.items() if item["id"] in checked and item["error"]]
        if errors:
            raise RuntimeError(errors[0])
