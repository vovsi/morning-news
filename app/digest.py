"""Digest job: collect posts from channels, filter them one by one via LLM, store the feed."""
import asyncio
import html
import json
import logging
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Awaitable, Callable

from . import archive, db
from .profile import user_profile
from .config import settings
from . import dedup
from .db import ChannelState, Decision, DigestStatus, ItemRestored, RuleState
from .i18n import t
from .llm import LLMError, LLMService
from .rules import resolve_decision
from .telegram import Post, TelegramService

log = logging.getLogger("morning-news.digest")


class DigestError(Exception):
    pass


class Phase:
    IDLE = "idle"
    COLLECTING = "collecting"
    DEDUP = "dedup"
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
    total: int = 0          # collected, duplicates included
    duplicates: int = 0     # removed as copies of another channel's post
    processed: int = 0
    shown: int = 0
    hidden: int = 0
    errors: int = 0
    llm_used: bool = False
    refilter: bool = False  # re-filtering items already in the feed, not building a digest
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
            eta = round(per_item * (self.total - self.duplicates - self.processed), 1)
        data["eta"] = eta
        data["estimated_total"] = round(data["elapsed"] + eta, 1) if eta is not None else None
        for key in ("started_at", "filter_started_at", "finished_at"):
            data.pop(key)
        return data


TAG_RE = re.compile(r"<[^>]+>")


def plain_text(text_html: str | None) -> str:
    return html.unescape(TAG_RE.sub(" ", (text_html or "").replace("<br>", "\n"))).strip()


def item_text(item: dict) -> str:
    """Text of a feed item for the LLM: the combined news when duplicates were merged, else the post."""
    return item.get("merged_text") or plain_text(item.get("text_html"))


def _also_in(copies: list[Post]) -> list[dict[str, str | None]]:
    """Other channels that posted the same news (removed duplicates), for the item card."""
    return [
        {"channel": c.channel["title"], "username": c.channel.get("username"), "link": c.link}
        for c in copies
    ]


def _source(post: Post, media: list[dict[str, str]]) -> dict[str, Any]:
    """An original post a combined news item was made of, shown in the "Sources" window."""
    return {
        "channel": post.channel["title"],
        "username": post.channel.get("username"),
        "avatar": post.channel.get("avatar"),
        "link": post.link,
        "posted_at": post.posted_at.isoformat(),
        "text_html": post.text_html,
        "media": media,
    }


def default_since() -> datetime:
    """Start of yesterday in the configured timezone."""
    local_now = datetime.now(settings.timezone)
    start = (local_now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


def day_start(day: date) -> datetime:
    """Start of the day in the configured timezone, as UTC."""
    return datetime.combine(day, dtime.min, settings.timezone).astimezone(timezone.utc)


async def group_posts(
    posts: list[Post], confirm: Callable[[int, int], Awaitable[bool]] | None = None,
) -> list[tuple[Post, list[Post]]]:
    """Posts (in posting order) grouped as (kept post, its copies from other channels).

    Sure copies are found by text overlap; `confirm(kept, candidate)` decides borderline ones.
    """
    by_channel: dict[int, list[str]] = {}
    for post in posts:
        by_channel.setdefault(post.channel["id"], []).append(post.text_plain)
    ignore = {channel_id: dedup.boilerplate(texts) for channel_id, texts in by_channel.items()}
    prints = [
        dedup.fingerprint(
            post.text_plain, str(post.channel["id"]), post.origin, post.posted_at, ignore[post.channel["id"]],
        )
        for post in posts
    ]
    groups = await dedup.group_duplicates(prints, confirm)
    return [(posts[kept], [posts[i] for i in copies]) for kept, copies in groups.items()]


class DigestRunner:
    def __init__(self, telegram: TelegramService, llm: LLMService) -> None:
        self.telegram = telegram
        self.llm = llm
        self.state = Progress()
        self._task: asyncio.Task | None = None
        self._llm_ok = True  # the LLM failed during this run: skip further optional calls

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(
        self, first_since: datetime | None, date_from: date | None = None, date_to: date | None = None,
    ) -> int:
        """Collect news since the last successful digest of each channel up to now.

        Channels that were never fetched (first run, newly added) start from `first_since`
        (start of yesterday by default). Watermarks move only on a successful digest,
        so cancelled or failed runs never lose news.

        With `date_from`/`date_to` (local days, inclusive) all channels are read for that period
        instead, and the watermarks stay: the next regular digest still starts where the last one ended.
        """
        if self.running:
            raise DigestError(t("digest.running"))
        custom = date_from is not None or date_to is not None
        if custom:
            today = datetime.now(settings.timezone).date()
            date_from = date_from or date_to
            date_to = date_to or date_from
            if date_from > date_to:
                raise DigestError(t("digest.bad_period"))
            if date_from > today:
                raise DigestError(t("digest.future_period"))
        await self.telegram.authorized_client()

        channels = db.query(
            "SELECT * FROM channels WHERE enabled = ? ORDER BY title",
            (ChannelState.ENABLED,),
        )
        if not channels:
            raise DigestError(t("digest.no_channels"))
        rules = db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))
        if rules:
            await self.llm.current_model()  # fail fast if LM Studio is down

        until = datetime.now(timezone.utc)
        if custom:
            until = min(until, day_start(date_to + timedelta(days=1)))
            for channel in channels:
                channel["since"] = day_start(date_from)
        else:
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
        self._llm_ok = True
        self._task = asyncio.create_task(self._run(digest_id, channels, rules, until, move_watermarks=not custom))
        return digest_id

    async def cancel(self) -> None:
        if self.running:
            self._task.cancel()

    async def refilter(self, digest_id: int, item_ids: list[int]) -> int:
        """Check items shown in the feed against the current rules again; matching ones get hidden.

        Items the user brought back with "Wrongly hidden" are left alone.
        """
        if self.running:
            raise DigestError(t("digest.running"))
        rules = db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))
        if not rules:
            raise DigestError(t("digest.no_rules"))
        ids = list(dict.fromkeys(item_ids))
        items = []
        if ids:
            marks = ",".join("?" * len(ids))
            items = db.query(
                "SELECT id, channel_title, text_html, merged_text FROM digest_items "
                f"WHERE digest_id = ? AND decision = ? AND restored = ? AND id IN ({marks}) ORDER BY posted_at, id",
                (digest_id, Decision.SHOW, ItemRestored.NO, *ids),
            )
        if not items:
            raise DigestError(t("digest.nothing_to_refilter"))
        await self.llm.current_model()  # fail fast if LM Studio is down

        now = time.monotonic()
        self.state = Progress(
            running=True,
            digest_id=digest_id,
            status=DigestStatus.RUNNING,
            phase=Phase.FILTERING,
            total=len(items),
            llm_used=True,
            refilter=True,
            started_at=now,
            filter_started_at=now,
        )
        self._task = asyncio.create_task(self._refilter_run(digest_id, items, rules))
        return digest_id

    async def _refilter_run(self, digest_id: int, items: list[dict], rules: list[dict]) -> None:
        st = self.state
        status, error = DigestStatus.DONE, None
        semaphore = asyncio.Semaphore(settings.llm_concurrency)
        profile = user_profile()

        async def worker(item: dict) -> None:
            async with semaphore:
                decision, reason, rule_id, relevance = await self._evaluate(
                    item_text(item), item["channel_title"], rules, profile,
                )
                if decision == Decision.HIDE:
                    db.execute(
                        "UPDATE digest_items SET decision = ?, reason = ?, rule_id = ?, personal_relevance = ? "
                        "WHERE id = ? AND decision = ?",
                        (Decision.HIDE, reason, rule_id, relevance, item["id"], Decision.SHOW),
                    )
                    db.execute(
                        "UPDATE digests SET hidden = hidden + 1, shown = shown - 1 WHERE id = ?",
                        (digest_id,),
                    )
                    st.hidden += 1
                else:
                    # Replace the reason of the previous check (e.g. an old LLM error).
                    db.execute(
                        "UPDATE digest_items SET reason = ?, personal_relevance = ? WHERE id = ? AND decision = ?",
                        (reason, relevance, item["id"], Decision.SHOW),
                    )
                    st.shown += 1
                st.processed += 1

        try:
            await asyncio.gather(*(worker(item) for item in items))
        except asyncio.CancelledError:
            status, error = DigestStatus.CANCELLED, t("digest.cancelled")
        except Exception as e:
            log.exception("refilter of digest %s failed", digest_id)
            status, error = DigestStatus.FAILED, str(e)
        finally:
            st.running = False
            st.phase = Phase.DONE
            st.status = status
            st.error = error
            st.finished_at = time.monotonic()

    async def _run(
        self, digest_id: int, channels: list[dict], rules: list[dict], until: datetime, move_watermarks: bool = True,
    ) -> None:
        st = self.state
        status, error = DigestStatus.DONE, None
        fetched: list[dict] = []
        try:
            posts, fetched = await self._collect(channels, until)
            st.phase = Phase.DEDUP
            unique = await self._dedup(posts)
            # Before filtering: hidden news are archived too. A failure here fails the digest,
            # so the watermarks stay and the posts are fetched (and archived) again next time.
            added = archive.save(unique)
            log.info("archived %s new of %s posts", added, len(posts))
            st.phase = Phase.FILTERING
            st.filter_started_at = time.monotonic()
            # Only LLM calls are limited here: media downloads run alongside them.
            llm_slots = asyncio.Semaphore(settings.llm_concurrency)
            profile = user_profile()
            await asyncio.gather(*(
                self._process(digest_id, post, rules, profile, copies, llm_slots) for post, copies in unique
            ))
            for channel in fetched if move_watermarks else []:
                db.execute(
                    "UPDATE channels SET fetched_until = ? WHERE id = ?",
                    (until.isoformat(), channel["id"]),
                )
        except asyncio.CancelledError:
            status, error = DigestStatus.CANCELLED, t("digest.cancelled")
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
                "duplicates = ?, errors = ?, error = ? WHERE id = ?",
                (status, db.now_iso(), st.total, st.shown, st.hidden, st.duplicates, st.errors, error, digest_id),
            )
            self._cleanup_old()

    async def _collect(self, channels: list[dict], until: datetime) -> tuple[list[Post], list[dict]]:
        st = self.state
        posts: list[Post] = []
        fetched: list[dict] = []
        slots = asyncio.Semaphore(settings.tg_concurrency)

        async def fetch(channel: dict) -> None:
            async with slots:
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

        await asyncio.gather(*(fetch(channel) for channel in channels))
        st.current_channel = ""
        posts.sort(key=lambda p: p.posted_at)
        return posts, fetched

    async def _dedup(self, posts: list[Post]) -> list[tuple[Post, list[Post]]]:
        """Group copies of the same news from other channels under the fullest post.

        Sure copies are found by text overlap; borderline ones (rewritten, translated) are
        confirmed by the LLM. If the LLM fails, borderline posts are simply kept.
        """
        async def confirm(kept: int, candidate: int) -> bool:
            if not self._llm_ok:
                return False
            first, second = posts[kept], posts[candidate]
            try:
                return await self.llm.same_news(
                    first.text_plain, first.channel["title"], second.text_plain, second.channel["title"],
                )
            except LLMError as e:
                log.warning("duplicate check skipped, LLM failed: %s", e)
                self._llm_ok = False
                return False

        groups = await group_posts(posts, confirm)
        self.state.duplicates = sum(len(copies) for _, copies in groups)
        if self.state.duplicates:
            log.info("removed %s duplicates of %s posts", self.state.duplicates, len(posts))
        return groups

    async def _evaluate(
        self, text: str, channel_title: str, rules: list[dict], profile: str | None,
    ) -> tuple[str, str | None, int | None, int | None]:
        """Decision, reason, hiding rule id and personal relevance for one post.

        Any LLM failure shows the post unfiltered — the feed never breaks because of the model.
        """
        if not text.strip():
            # A picture, a file, an audio with no words: nothing to read in the feed.
            return Decision.HIDE, t("digest.empty_post"), None, None
        if not rules:
            return Decision.SHOW, None, None, None
        try:
            verdict = await self.llm.decide(text, channel_title, rules, profile)
        except LLMError as e:
            log.warning("LLM failed for a post of %s, shown unfiltered: %s", channel_title, e)
            self.state.errors += 1
            return Decision.SHOW, t("digest.llm_error", error=e), None, None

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

    async def _process(
        self,
        digest_id: int,
        post: Post,
        rules: list[dict],
        profile: str | None,
        copies: list[Post] | None = None,
        llm_slots: asyncio.Semaphore | None = None,
    ) -> None:
        st = self.state
        copies = copies or []
        llm_slots = llm_slots or asyncio.Semaphore(1)

        async def judge() -> tuple[str | None, tuple[str, str | None, int | None, int | None]]:
            async with llm_slots:
                merged = await self._combine(post, copies) if copies else None
                verdict = await self._evaluate(merged or post.text_plain, post.channel["title"], rules, profile)
            return merged, verdict

        # Media is kept for hidden items too: "Wrongly hidden" brings them back intact.
        # It downloads while the LLM works, so the model never waits for Telegram.
        (merged_text, (decision, reason, rule_id, relevance)), all_media = await asyncio.gather(
            judge(),
            asyncio.gather(*(self._media(digest_id, member) for member in [post, *copies])),
        )
        media = all_media[0]
        sources = None
        if copies:
            members = sorted([post, *copies], key=lambda p: p.posted_at)
            source_media = {id(member): m for member, m in zip([post, *copies], all_media)}
            sources = [_source(member, source_media[id(member)]) for member in members]
            # The fullest post may have no pictures while a copy does.
            media = media or next((m for m in source_media.values() if m), [])

        db.execute(
            "INSERT INTO digest_items(digest_id, channel_title, channel_username, channel_avatar, message_id, "
            "posted_at, text_html, link, media, decision, reason, rule_id, personal_relevance, also_in, "
            "merged_text, sources) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                json.dumps(_also_in(copies), ensure_ascii=False) if copies else None,
                merged_text,
                json.dumps(sources, ensure_ascii=False) if sources else None,
            ),
        )
        st.processed += 1
        if decision == Decision.SHOW:
            st.shown += 1
        else:
            st.hidden += 1

    async def _media(self, digest_id: int, post: Post) -> list[dict[str, str]]:
        # Per channel folder: message ids of different channels collide.
        folder = f"{digest_id}/{post.channel['id']}"
        return await self.telegram.download_media(
            post, settings.media_dir / "digests" / folder, f"/media/digests/{folder}",
        )

    async def _combine(self, post: Post, copies: list[Post]) -> str | None:
        """One news text from the post and its copies; None (the fullest post is shown) if the LLM fails."""
        if not self._llm_ok:
            return None
        members = sorted([post, *copies], key=lambda p: p.posted_at)
        texts = [(m.text_plain, m.channel["title"]) for m in members if m.text_plain.strip()]
        if len(texts) < 2:
            return None
        try:
            return await self.llm.combine_news(texts)
        except LLMError as e:
            log.warning("duplicates of %s not combined, LLM failed: %s", post.channel["title"], e)
            self._llm_ok = False
            return None

    @staticmethod
    def _cleanup_old() -> None:
        old = db.query(
            "SELECT id FROM digests WHERE status <> ? ORDER BY id DESC LIMIT -1 OFFSET ?",
            (DigestStatus.RUNNING, settings.keep_digests),
        )
        for row in old:
            db.execute("DELETE FROM digests WHERE id = ?", (row["id"],))
            shutil.rmtree(settings.media_dir / "digests" / str(row["id"]), ignore_errors=True)
