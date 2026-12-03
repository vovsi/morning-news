"""Digest job: collect posts from channels, filter them one by one via LLM, store the feed."""
import asyncio
import json
import logging
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db
from .config import settings
from .db import ChannelState, Decision, DigestStatus, RuleState, SettingKey
from .llm import LLMError, LLMService
from .rules import resolve_decision
from .telegram import Post, TelegramService

log = logging.getLogger("morning-news.digest")


class DigestError(Exception):
    pass


class Phase:
    IDLE = "idle"
    COLLECTING = "collecting"
    FILTERING = "filtering"
    DONE = "done"


@dataclass
class Progress:
    running: bool = False
    digest_id: int | None = None
    status: str | None = None
    phase: str = Phase.IDLE
    channels_total: int = 0
    channels_done: int = 0
    current_channel: str = ""
    total: int = 0
    processed: int = 0
    shown: int = 0
    hidden: int = 0
    errors: int = 0
    llm_used: bool = False
    period_from: str = ""
    period_to: str = ""
    error: str | None = None
    channel_errors: list[str] = field(default_factory=list)
    started_at: float = 0.0
    filter_started_at: float = 0.0
    finished_at: float = 0.0

    def snapshot(self) -> dict[str, Any]:
        now = self.finished_at or time.monotonic()
        data = asdict(self)
        data["elapsed"] = round(now - self.started_at, 1) if self.started_at else 0
        eta = None
        if self.phase == Phase.FILTERING and self.processed and self.total:
            per_item = (now - self.filter_started_at) / self.processed
            eta = round(per_item * (self.total - self.processed), 1)
        data["eta"] = eta
        data["estimated_total"] = round(data["elapsed"] + eta, 1) if eta is not None else None
        for key in ("started_at", "filter_started_at", "finished_at"):
            data.pop(key)
        return data


def default_since() -> datetime:
    """Start of yesterday in the configured timezone."""
    local_now = datetime.now(settings.timezone)
    start = (local_now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


class DigestRunner:
    def __init__(self, telegram: TelegramService, llm: LLMService) -> None:
        self.telegram = telegram
        self.llm = llm
        self.state = Progress()
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, first_since: datetime | None) -> int:
        """Collect news since the last successful digest of each channel up to now.

        Channels that were never fetched (first run, newly added) start from `first_since`
        (start of yesterday by default). Watermarks move only on a successful digest,
        so cancelled or failed runs never lose news.
        """
        if self.running:
            raise DigestError("Сводка уже формируется")
        await self.telegram.authorized_client()

        channels = db.query(
            "SELECT * FROM channels WHERE enabled = ? ORDER BY title",
            (ChannelState.ENABLED,),
        )
        if not channels:
            raise DigestError("Нет активных каналов — добавьте их в настройках")
        rules = db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))
        if rules:
            await self.llm.current_model()  # fail fast if LM Studio is down

        until = datetime.now(timezone.utc)
        fallback = (first_since or default_since()).astimezone(timezone.utc)
        for channel in channels:
            watermark = channel.get("fetched_until")
            channel["since"] = datetime.fromisoformat(watermark) if watermark else fallback
        since = min(channel["since"] for channel in channels)

        digest_id = db.execute(
            "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)",
            (DigestStatus.RUNNING, since.isoformat(), until.isoformat(), db.now_iso()),
        )
        self.state = Progress(
            running=True,
            digest_id=digest_id,
            status=DigestStatus.RUNNING,
            phase=Phase.COLLECTING,
            channels_total=len(channels),
            llm_used=bool(rules),
            period_from=since.isoformat(),
            period_to=until.isoformat(),
            started_at=time.monotonic(),
        )
        self._task = asyncio.create_task(self._run(digest_id, channels, rules, until))
        return digest_id

    async def cancel(self) -> None:
        if self.running:
            self._task.cancel()

    async def _run(self, digest_id: int, channels: list[dict], rules: list[dict], until: datetime) -> None:
        st = self.state
        status, error = DigestStatus.DONE, None
        fetched: list[dict] = []
        try:
            posts, fetched = await self._collect(channels, until)
            st.phase = Phase.FILTERING
            st.filter_started_at = time.monotonic()
            semaphore = asyncio.Semaphore(settings.llm_concurrency if rules else 4)
            profile = db.get_setting(SettingKey.PROFILE)

            async def worker(post: Post) -> None:
                async with semaphore:
                    await self._process(digest_id, post, rules, profile)

            await asyncio.gather(*(worker(p) for p in posts))
            for channel in fetched:
                db.execute(
                    "UPDATE channels SET fetched_until = ? WHERE id = ?",
                    (until.isoformat(), channel["id"]),
                )
        except asyncio.CancelledError:
            status, error = DigestStatus.CANCELLED, "Отменено пользователем"
        except Exception as e:
            log.exception("digest %s failed", digest_id)
            status, error = DigestStatus.FAILED, str(e)
        finally:
            st.running = False
            st.phase = Phase.DONE
            st.status = status
            st.error = error
            st.finished_at = time.monotonic()
            if st.channel_errors and not error:
                error = "; ".join(st.channel_errors)
            db.execute(
                "UPDATE digests SET status = ?, finished_at = ?, total = ?, shown = ?, hidden = ?, "
                "errors = ?, error = ? WHERE id = ?",
                (status, db.now_iso(), st.total, st.shown, st.hidden, st.errors, error, digest_id),
            )
            self._cleanup_old()

    async def _collect(self, channels: list[dict], until: datetime) -> tuple[list[Post], list[dict]]:
        st = self.state
        posts: list[Post] = []
        fetched: list[dict] = []
        for channel in channels:
            st.current_channel = channel["title"]
            try:
                posts.extend(await self.telegram.fetch_posts(channel, channel["since"], until))
                fetched.append(channel)
            except Exception as e:
                log.warning("fetch failed for %s: %s", channel["title"], e)
                st.errors += 1
                st.channel_errors.append(f"{channel['title']}: {e}")
            st.channels_done += 1
            st.total = len(posts)
        st.current_channel = ""
        posts.sort(key=lambda p: p.posted_at)
        return posts, fetched

    async def _evaluate(
        self, post: Post, rules: list[dict], profile: str | None,
    ) -> tuple[str, str | None, int | None, int | None]:
        """Decision, reason, hiding rule id and personal relevance for one post.

        Any LLM failure shows the post unfiltered — the feed never breaks because of the model.
        """
        if not rules or not post.text_plain.strip():
            return Decision.SHOW, None, None, None
        try:
            verdict = await self.llm.decide(post.text_plain, post.channel["title"], rules, profile)
        except LLMError as e:
            log.warning("LLM failed for %s/%s, shown unfiltered: %s", post.channel["title"], post.message_id, e)
            self.state.errors += 1
            return Decision.SHOW, f"Ошибка нейросети, показано по умолчанию: {e}", None, None

        resolution = resolve_decision(
            verdict.matched_rule_ids,
            verdict.personal_relevance,
            {rule["id"] for rule in rules},
            settings.personal_relevance_threshold,
        )
        reason = verdict.reason or None
        if resolution.rule_id is not None:
            # The reason shown to the user is the rule itself.
            reason = next(rule["rule"] for rule in rules if rule["id"] == resolution.rule_id)
            db.execute("UPDATE filters SET hits = hits + 1 WHERE id = ?", (resolution.rule_id,))
        return resolution.decision, reason, resolution.rule_id, verdict.personal_relevance

    async def _process(self, digest_id: int, post: Post, rules: list[dict], profile: str | None) -> None:
        st = self.state
        decision, reason, rule_id, relevance = await self._evaluate(post, rules, profile)

        # Media is kept for hidden items too: "Зря скрыто" brings them back intact.
        media = await self.telegram.download_media(
            post,
            settings.media_dir / "digests" / str(digest_id),
            f"/media/digests/{digest_id}",
        )

        db.execute(
            "INSERT INTO digest_items(digest_id, channel_title, channel_username, channel_avatar, message_id, "
            "posted_at, text_html, link, media, decision, reason, rule_id, personal_relevance) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                digest_id,
                post.channel["title"],
                post.channel.get("username"),
                post.channel.get("avatar"),
                post.message_id,
                post.posted_at.isoformat(),
                post.text_html,
                post.link,
                json.dumps(media, ensure_ascii=False),
                decision,
                reason,
                rule_id,
                relevance,
            ),
        )
        st.processed += 1
        if decision == Decision.SHOW:
            st.shown += 1
        else:
            st.hidden += 1

    @staticmethod
    def _cleanup_old() -> None:
        old = db.query(
            "SELECT id FROM digests WHERE status <> ? ORDER BY id DESC LIMIT -1 OFFSET ?",
            (DigestStatus.RUNNING, settings.keep_digests),
        )
        for row in old:
            db.execute("DELETE FROM digests WHERE id = ?", (row["id"],))
            shutil.rmtree(settings.media_dir / "digests" / str(row["id"]), ignore_errors=True)
