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

from . import archive, db, ranking, taste
from .profile import user_profile
from .config import settings
from . import dedup
from .db import ChannelState, Decision, DigestStatus, FilterSystem, ItemExplored, ItemRestored, Mark, RuleState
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
    reranked: bool = False  # ...and every unread item is decided anew, not only hidden by the rules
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


@dataclass(frozen=True)
class Verdict:
    """What a filter system decided about a news."""
    decision: str
    reason: str | None = None
    rule_id: int | None = None      # 1.0
    relevance: int | None = None    # 1.0
    score: float | None = None      # learning systems
    explored: int = ItemExplored.NO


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


def _digest_hours(digest: dict) -> float:
    """Length of the digest's period; digests made before it was stored: from the start to the end."""
    if digest["hours"] is not None:
        return digest["hours"]
    start, end = (datetime.fromisoformat(digest[key]) for key in ("period_from", "period_to"))
    return max(0.0, (end - start).total_seconds() / 3600)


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


def _active_rules() -> list[dict]:
    return db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))


class DigestRunner:
    def __init__(self, telegram: TelegramService, llm: LLMService) -> None:
        self.telegram = telegram
        self.llm = llm
        self.ranker = taste.Ranker(llm)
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
        system = taste.system()
        learning = system in FilterSystem.LEARNING
        rules = [] if learning else _active_rules()
        # Fail fast if LM Studio is down.
        if learning:
            await self.ranker.check(system)
        elif rules:
            await self.llm.current_model()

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
        # The mean: one new channel read since yesterday must not make the whole feed longer.
        hours = sum((until - channel["since"]).total_seconds() for channel in channels) / len(channels) / 3600

        digest_id = db.execute(
            "INSERT INTO digests(status, period_from, period_to, started_at, system, hours) VALUES(?, ?, ?, ?, ?, ?)",
            (DigestStatus.RUNNING, since.isoformat(), until.isoformat(), db.now_iso(), system, max(hours, 0)),
        )
        self.state = Progress(
            running=True,
            digest_id=digest_id,
            status=DigestStatus.RUNNING,
            phase=Phase.COLLECTING,
            channels_total=len(channels),
            llm_used=learning or bool(rules),
            period_from=since.isoformat(),
            period_to=until.isoformat(),
            started_at=time.monotonic(),
        )
        self._llm_ok = True
        self._task = asyncio.create_task(self._run(
            digest_id, channels, rules, until, move_watermarks=not custom, system=system, hours=max(hours, 0),
        ))
        return digest_id

    async def cancel(self) -> None:
        if self.running:
            self._task.cancel()

    async def refilter(self, digest_id: int, item_ids: list[int]) -> int:
        """Filter the feed again with the filter system chosen now.

        1.0 on its own feed: items shown are checked against the current rules, matching ones get hidden.
        Otherwise every item the user hasn't read or marked is decided anew, hidden ones too.
        Items the user brought back with "Wrongly hidden" are left alone.
        """
        if self.running:
            raise DigestError(t("digest.running"))
        system = taste.system()
        rules = [] if system in FilterSystem.LEARNING else _active_rules()
        if system == FilterSystem.RULES and not rules:
            raise DigestError(t("digest.no_rules"))
        digest = db.query_one("SELECT * FROM digests WHERE id = ?", (digest_id,))
        if digest is None:
            raise DigestError(t("api.digest_not_found"))
        if system != FilterSystem.RULES or digest["system"] != system:
            return await self._start_rerank(digest, system, rules)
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

    async def _start_rerank(self, digest: dict, system: str, rules: list[dict]) -> int:
        marks = ",".join("?" * len(Mark.EXPLICIT))
        items = [item for item in db.query(
            "SELECT id, channel_title, text_html, merged_text FROM digest_items i "
            "WHERE digest_id = ? AND restored = ? AND (seen_at IS NULL OR decision = ?) AND NOT EXISTS ("
            f"SELECT 1 FROM taste_marks m WHERE m.item_id = i.id AND m.mark IN ({marks})) ORDER BY posted_at, id",
            (digest["id"], ItemRestored.NO, Decision.HIDE, *Mark.EXPLICIT),
        ) if item_text(item)]
        if not items:
            raise DigestError(t("digest.nothing_to_refilter"))
        if rules:
            await self.llm.current_model()
        else:
            await self.ranker.check(system)
        now = time.monotonic()
        self.state = Progress(
            running=True, digest_id=digest["id"], status=DigestStatus.RUNNING, phase=Phase.FILTERING,
            total=len(items), llm_used=True, refilter=True, reranked=True, started_at=now, filter_started_at=now,
        )
        self._task = asyncio.create_task(self._rerank_run(digest, items, system, rules))
        return digest["id"]

    async def _rerank_run(self, digest: dict, items: list[dict], system: str, rules: list[dict]) -> None:
        """Nothing is changed until every item is decided: a cancelled or failed run leaves the feed as it was."""
        st = self.state
        status, error = DigestStatus.DONE, None
        profile = user_profile()
        slots = asyncio.Semaphore(settings.llm_concurrency)

        async def by_rules(item: dict) -> Verdict:
            async with slots:
                verdict = await self._evaluate(item_text(item), item["channel_title"], rules, profile)
            st.processed += 1
            return verdict

        try:
            if system == FilterSystem.RULES:
                verdicts = list(await asyncio.gather(*(by_rules(item) for item in items)))
            else:
                # News already read in this feed have used up a part of its budget.
                read = db.query_one(
                    "SELECT COUNT(*) AS n FROM digest_items WHERE digest_id = ? AND decision = ? AND seen_at IS NOT NULL",
                    (digest["id"], Decision.SHOW),
                )["n"]
                budget = max(1, ranking.day_budget(taste.news_per_day(), _digest_hours(digest)) - read)
                news = [taste.News(item["channel_title"], item_text(item)) for item in items]
                verdicts = await self._rank(system, news, profile, budget)
            with db.transaction() as conn:
                for item, v in zip(items, verdicts):
                    conn.execute(
                        "UPDATE digest_items SET decision = ?, reason = ?, rule_id = ?, personal_relevance = ?, "
                        "score = ?, explored = ? WHERE id = ?",
                        (v.decision, v.reason, v.rule_id, v.relevance, v.score, v.explored, item["id"]),
                    )
                conn.execute("UPDATE digests SET system = ? WHERE id = ?", (system, digest["id"]))
            db.recount_digest(digest["id"])
            st.shown = sum(v.decision == Decision.SHOW for v in verdicts)
            st.hidden = len(verdicts) - st.shown
        except asyncio.CancelledError:
            status, error = DigestStatus.CANCELLED, t("digest.cancelled")
        except Exception as e:
            log.exception("filtering digest %s again failed", digest["id"])
            status, error = DigestStatus.FAILED, str(e)
        finally:
            st.running = False
            st.phase = Phase.DONE
            st.status = status
            st.error = error
            st.finished_at = time.monotonic()

    async def _rank(self, system: str, news: list[taste.News], profile: str | None, budget: int) -> list[Verdict]:
        """Verdicts of a learning system: the best news within the budget are shown."""
        def done(n: int) -> None:
            self.state.processed += n

        scores = await self.ranker.score(system, news, profile, done)
        choice = ranking.select(scores, budget)
        return [
            Verdict(
                Decision.SHOW if i in choice.shown else Decision.HIDE,
                reason=t("taste.score", percent=round(score.value * 100)) + (f" · {score.reason}" if score.reason else ""),
                score=score.value,
                explored=ItemExplored.YES if i in choice.explored else ItemExplored.NO,
            )
            for i, score in enumerate(scores)
        ]

    async def _refilter_run(self, digest_id: int, items: list[dict], rules: list[dict]) -> None:
        st = self.state
        status, error = DigestStatus.DONE, None
        semaphore = asyncio.Semaphore(settings.llm_concurrency)
        profile = user_profile()

        async def worker(item: dict) -> None:
            async with semaphore:
                verdict = await self._evaluate(item_text(item), item["channel_title"], rules, profile)
                if verdict.decision == Decision.HIDE:
                    db.execute(
                        "UPDATE digest_items SET decision = ?, reason = ?, rule_id = ?, personal_relevance = ? "
                        "WHERE id = ? AND decision = ?",
                        (Decision.HIDE, verdict.reason, verdict.rule_id, verdict.relevance, item["id"], Decision.SHOW),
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
                        (verdict.reason, verdict.relevance, item["id"], Decision.SHOW),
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
        system: str = FilterSystem.RULES, hours: float = 24,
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
            if system in FilterSystem.LEARNING:
                budget = ranking.day_budget(taste.news_per_day(), hours)
                await self._process_ranked(digest_id, unique, system, profile, budget, llm_slots)
            else:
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

    async def _evaluate(self, text: str, channel_title: str, rules: list[dict], profile: str | None) -> Verdict:
        """The verdict of 1.0 on one post.

        Any LLM failure shows the post unfiltered — the feed never breaks because of the model.
        """
        if not text.strip():
            # A picture, a file, an audio with no words: nothing to read in the feed.
            return Verdict(Decision.HIDE, t("digest.empty_post"))
        if not rules:
            return Verdict(Decision.SHOW)
        try:
            verdict = await self.llm.decide(text, channel_title, rules, profile)
        except LLMError as e:
            log.warning("LLM failed for a post of %s, shown unfiltered: %s", channel_title, e)
            self.state.errors += 1
            return Verdict(Decision.SHOW, t("digest.llm_error", error=e))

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
        return Verdict(resolution.decision, reason, resolution.rule_id, verdict.personal_relevance)

    async def _process(
        self,
        digest_id: int,
        post: Post,
        rules: list[dict],
        profile: str | None,
        copies: list[Post] | None = None,
        llm_slots: asyncio.Semaphore | None = None,
    ) -> None:
        copies = copies or []
        llm_slots = llm_slots or asyncio.Semaphore(1)

        async def judge() -> tuple[str | None, Verdict]:
            async with llm_slots:
                merged = await self._combine(post, copies) if copies else None
                return merged, await self._evaluate(merged or post.text_plain, post.channel["title"], rules, profile)

        # Media is kept for hidden items too: "Wrongly hidden" brings them back intact.
        # It downloads while the LLM works, so the model never waits for Telegram.
        (merged_text, verdict), all_media = await asyncio.gather(judge(), self._all_media(digest_id, post, copies))
        self._store(digest_id, post, copies, merged_text, all_media, verdict)
        self.state.processed += 1

    async def _process_ranked(
        self, digest_id: int, groups: list[tuple[Post, list[Post]]], system: str, profile: str | None, budget: int,
        llm_slots: asyncio.Semaphore,
    ) -> None:
        """A learning system compares all the news with each other, so nothing is stored until all of them are scored."""
        async def combine(post: Post, copies: list[Post]) -> str | None:
            if not copies:
                return None
            async with llm_slots:
                return await self._combine(post, copies)

        media = asyncio.gather(*(self._all_media(digest_id, post, copies) for post, copies in groups))
        try:
            merged = await asyncio.gather(*(combine(post, copies) for post, copies in groups))
            texts = [combined or post.text_plain for combined, (post, _) in zip(merged, groups)]
            with_text = [i for i, text in enumerate(texts) if text.strip()]
            self.state.processed += len(groups) - len(with_text)
            ranked = await self._rank(
                system, [taste.News(groups[i][0].channel["title"], texts[i]) for i in with_text], profile, budget,
            )
            all_media = await media
        except BaseException:
            media.cancel()
            raise
        verdicts = dict(zip(with_text, ranked))
        empty = Verdict(Decision.HIDE, t("digest.empty_post"))
        for i, (post, copies) in enumerate(groups):
            self._store(digest_id, post, copies, merged[i], all_media[i], verdicts.get(i, empty))

    async def _all_media(self, digest_id: int, post: Post, copies: list[Post]) -> list[list[dict[str, str]]]:
        return await asyncio.gather(*(self._media(digest_id, member) for member in [post, *copies]))

    def _store(
        self, digest_id: int, post: Post, copies: list[Post], merged_text: str | None,
        all_media: list[list[dict[str, str]]], verdict: Verdict,
    ) -> None:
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
            "merged_text, sources, score, explored) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                verdict.decision,
                verdict.reason,
                verdict.rule_id,
                verdict.relevance,
                json.dumps(_also_in(copies), ensure_ascii=False) if copies else None,
                merged_text,
                json.dumps(sources, ensure_ascii=False) if sources else None,
                verdict.score,
                verdict.explored,
            ),
        )
        if verdict.decision == Decision.SHOW:
            self.state.shown += 1
        else:
            self.state.hidden += 1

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
