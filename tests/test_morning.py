"""Morning run: when it starts, steps one after another, a failed step doesn't stop the others, the progress file."""
import asyncio
import json
from dataclasses import replace
from datetime import date, datetime

import httpx
import pytest

from app import db, morning, watch
from app.config import settings
from app.db import ChannelState, DigestStatus, MorningEnabled, PeerKind, SettingKey
from app.digest import Phase, Progress
from app.i18n import Lang, set_lang
from app.morning import MorningRunner, RunStatus, StartResult, Step, StepProgress, StepStatus, WeeklyPeriod
from app.telegram import TelegramError

MORNING = datetime(2026, 12, 10, 7, 30, tzinfo=settings.timezone)


class FakeTelegram:
    def __init__(self, error: str | None = None):
        self.error = error

    async def authorized_client(self):
        if self.error:
            raise TelegramError(self.error)


class FakeLLM:
    async def models(self):
        return [{"id": "m", "loaded": True, "type": "llm"}]


class FakeDigest:
    def __init__(self, log: list):
        self.log = log
        self.state = Progress()
        self._task = None

    @property
    def running(self):
        return self._task is not None and not self._task.done()

    async def start(self, first_since):
        self.log.append("digest")
        self.state = Progress(running=True, status=DigestStatus.RUNNING, phase=Phase.FILTERING, total=12, duplicates=2)
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        for _ in range(10):
            await asyncio.sleep(0.01)
            self.state.processed += 1
            self.state.shown += 1
        self.state.running, self.state.phase, self.state.status = False, Phase.DONE, DigestStatus.DONE


class FakeChats:
    def __init__(self, log: list, error: str = "LM Studio fell over", nothing_new: bool = False):
        self.log = log
        self.running = False
        self.error, self.nothing_new = error, nothing_new

    def state(self):
        return {
            "running": self.running, "phase": None, "done": 0, "total": 0,
            "error": self.error, "nothing_new": self.nothing_new,
        }

    async def start(self, hours):
        self.log.append("chats")


class FakeWeekly:
    def __init__(self, log: list, error: str | None = None, nothing_new: bool = False):
        self.log = log
        self.running = False
        self.error, self.nothing_new = error, nothing_new
        self.period = None

    def state(self):
        return {
            "running": self.running, "loading": False, "missing": 0, "done": 0, "total": 0,
            "error": self.error, "nothing_new": self.nothing_new,
        }

    async def start(self, date_from, date_to):
        self.log.append("weekly")
        self.period = (date_from, date_to)


@pytest.fixture(autouse=True)
def database(monkeypatch):
    set_lang(Lang.RU)
    db.connect()
    for table in ("channels", "chat_sources", "outage_channels", "watch_items"):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM settings")
    db.set_setting(SettingKey.MORNING_ENABLED, MorningEnabled.ON)
    monkeypatch.setattr(morning, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(morning, "local_now", lambda: MORNING)
    monkeypatch.setattr(morning, "address", lambda: "")
    yield
    db.close()


def runner(log=None, telegram=None, weekly=None, watching=None) -> MorningRunner:
    log = [] if log is None else log
    return MorningRunner(FakeDigest(log), weekly or FakeWeekly(log), FakeChats(log), watching or watch.WatchRunner(None), telegram or FakeTelegram(), FakeLLM())


def test_off_by_default_until_turned_on():
    db.set_setting(SettingKey.MORNING_ENABLED, None)
    r = runner()
    assert asyncio.run(r.start()) == (StartResult.DISABLED, None)
    assert r.agent_seen_at == MORNING


def test_not_before_the_set_time():
    morning.save_settings(True, "08:15")
    assert asyncio.run(runner().start()) == (StartResult.TOO_EARLY, "08:15")


def test_once_a_day():
    db.set_setting(SettingKey.MORNING_LAST_RUN, MORNING.date().isoformat())
    assert asyncio.run(runner().start())[0] == StartResult.DONE_TODAY


def test_waits_for_telegram_after_wake():
    result, detail = asyncio.run(runner(telegram=FakeTelegram("no connection")).start())
    assert (result, detail) == (StartResult.NOT_READY, "no connection")
    assert db.get_setting(SettingKey.MORNING_LAST_RUN) is None


def test_bad_time_is_refused():
    with pytest.raises(ValueError):
        morning.save_settings(True, "7 утра")


def test_steps_run_one_after_another_and_a_failure_does_not_stop_them():
    now = db.now_iso()
    db.execute(
        "INSERT INTO channels(tg_id, title, enabled, created_at) VALUES(?, ?, ?, ?)", (1, "News", ChannelState.ENABLED, now),
    )
    db.execute(
        "INSERT INTO chat_sources(peer_kind, tg_id, title, created_at) VALUES(?, ?, ?, ?)", (PeerKind.CHANNEL, 2, "Town", now),
    )
    log: list = []
    r = runner(log)

    async def run():
        assert (await r.start())[0] == StartResult.STARTED
        assert (await r.start())[0] == StartResult.RUNNING
        await r._task

    asyncio.run(run())
    assert log == ["digest", "chats"]
    steps = {s.name: s.status for s in r.progress.steps}
    assert steps == {"digest": StepStatus.DONE, "outages": StepStatus.SKIPPED, "chats": StepStatus.FAILED}
    assert db.get_setting(SettingKey.MORNING_LAST_RUN) == MORNING.date().isoformat()

    saved = json.loads(morning.progress_path().read_text(encoding="utf-8"))
    assert saved["status"] == RunStatus.FAILED
    assert saved["percent"] == 100
    assert saved["news"] == {"collected": 12, "duplicates": 2, "shown": 10, "hidden": 0}
    assert saved["steps"][0]["total"] == 10 and saved["steps"][0]["processed"] == 10
    assert saved["steps"][2]["error"] == "LM Studio fell over"
    assert saved["steps"][1]["status"] == StepStatus.SKIPPED


def test_speed_and_eta_within_a_phase(monkeypatch):
    clock = iter([100.0, 160.0])
    monkeypatch.setattr(morning.time, "monotonic", lambda: next(clock))
    step = StepProgress("digest")
    step.update("filtering", 100, 10, 0.1)
    step.update("filtering", 100, 40, 0.4)
    assert step.speed_per_min == 30
    assert step.eta_sec == 120


def test_webhook_is_called_when_the_run_starts(monkeypatch):
    calls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(morning.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(morning, "settings", replace(settings, progress_webhook_url="http://uvula/morning-news/started"))
    r = runner()

    async def run():
        assert (await r.start())[0] == StartResult.STARTED
        await r._webhook
        await r._task

    asyncio.run(run())
    assert calls == [("POST", "http://uvula/morning-news/started", {"event": "started", "started_at": MORNING.isoformat()})]


def test_a_failing_webhook_does_not_stop_the_run(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(morning.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(morning, "settings", replace(settings, progress_webhook_url="http://uvula/morning-news/started"))
    r = runner()

    async def run():
        await r.start()
        await r._webhook
        await r._task

    asyncio.run(run())
    assert r.progress.status == RunStatus.DONE


def test_chats_with_nothing_new_are_done_not_failed():
    db.execute(
        "INSERT INTO chat_sources(peer_kind, tg_id, title, created_at) VALUES(?, ?, ?, ?)",
        (PeerKind.CHANNEL, 2, "Town", db.now_iso()),
    )
    log: list = []
    r = MorningRunner(
        FakeDigest(log), FakeWeekly(log), FakeChats(log, "no new messages", nothing_new=True), watch.WatchRunner(None), FakeTelegram(), FakeLLM(),
    )

    async def run():
        await r.start()
        await r._task

    asyncio.run(run())
    chats = next(s for s in r.progress.steps if s.name == "chats")
    assert (chats.status, chats.note, chats.error) == (StepStatus.DONE, "no new messages", None)
    assert r.progress.status == RunStatus.DONE


def _channel():
    db.execute(
        "INSERT INTO channels(tg_id, title, enabled, created_at) VALUES(?, ?, ?, ?)",
        (1, "News", ChannelState.ENABLED, db.now_iso()),
    )


def test_only_the_chosen_steps_run_with_the_digest_period():
    _channel()
    morning.save_settings(True, "07:00", [Step.WEEKLY, Step.DIGEST], WeeklyPeriod.DAYS_3)
    log: list = []
    weekly = FakeWeekly(log)
    r = runner(log, weekly=weekly)

    async def run():
        await r.start()
        await r._task

    asyncio.run(run())
    assert log == ["digest", "weekly"]
    assert [s.name for s in r.progress.steps] == [Step.DIGEST, Step.WEEKLY]
    assert weekly.period == (date(2026, 12, 7), date(2026, 12, 9))
    assert r.state()["selected_steps"] == [Step.DIGEST, Step.WEEKLY]
    assert r.state()["weekly_period"] == WeeklyPeriod.DAYS_3


def test_digest_with_no_news_is_done_not_failed():
    _channel()
    morning.save_settings(True, "07:00", [Step.WEEKLY])
    r = runner(weekly=FakeWeekly([], "no news", nothing_new=True))

    async def run():
        await r.start()
        await r._task

    asyncio.run(run())
    assert (r.progress.steps[0].status, r.progress.steps[0].note) == (StepStatus.DONE, "no news")


def test_no_steps_and_unknown_ones_are_refused():
    for steps in ([], ["news"]):
        with pytest.raises(ValueError):
            morning.save_settings(True, "07:00", steps)
    with pytest.raises(ValueError):
        morning.save_settings(True, "07:00", None, "decade")
    assert morning.selected_steps() == list(Step.DEFAULT)


@pytest.mark.parametrize("period, expected", [
    (WeeklyPeriod.YESTERDAY, (date(2026, 12, 9), date(2026, 12, 9))),
    (WeeklyPeriod.SINCE_YESTERDAY, (date(2026, 12, 9), date(2026, 12, 10))),
    (WeeklyPeriod.DAYS_7, (date(2026, 12, 3), date(2026, 12, 9))),
    (WeeklyPeriod.THIS_WEEK, (date(2026, 12, 7), date(2026, 12, 10))),
    (WeeklyPeriod.LAST_WEEK, (date(2026, 11, 30), date(2026, 12, 6))),
])
def test_digest_period_dates(period, expected):
    assert morning.period_dates(period, date(2026, 12, 10)) == expected


def run_watch_step(monkeypatch, status="not_yet", error=None):
    async def check(self, http, text):
        if error:
            raise watch.WatchError(error)
        return {"status": status, "answer": "", "when": "", "sources": [{"title": "x"}], "queries": [], "web_error": None}

    monkeypatch.setattr(watch.WatchRunner, "check", check)
    morning.save_settings(True, "07:00", [Step.WATCH])
    r = runner()

    async def run():
        await r.start(force=True)
        await r._task

    asyncio.run(run())
    step = r.progress.steps[0]
    return step.status, step.note or step.error, step.processed


def test_watch_step(monkeypatch):
    assert run_watch_step(monkeypatch)[0] == StepStatus.SKIPPED
    watch.add("Season 3")
    watch.add("Season 4")
    assert run_watch_step(monkeypatch, error="down")[:2] == (StepStatus.FAILED, "down")
    assert run_watch_step(monkeypatch) == (StepStatus.DONE, None, 2)
    assert run_watch_step(monkeypatch)[:2] == (StepStatus.DONE, "Сегодня всё уже проверено")


def test_watch_step_with_everything_finished(monkeypatch):
    watch.add("Season 3")
    run_watch_step(monkeypatch, "happened")
    assert run_watch_step(monkeypatch)[:2] == (StepStatus.DONE, "Всё уже случилось, проверять нечего")
