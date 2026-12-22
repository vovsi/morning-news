"""Outages page: power and water at the user's address.

"Analyze" reads the outage channels, the AI finds the outage intervals that concern the user's address
(and the power outage group), and the current state is worked out from these intervals every time
the page is opened, so it stays right as time goes by.
"""
import asyncio
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from . import db
from .profile import address, user_profile
from .config import settings
from .db import SettingKey, Utility
from .i18n import t
from .llm import OUTAGE_KINDS, OUTAGE_SCOPES, LLMError, LLMService
from .telegram import TelegramError, TelegramService

log = logging.getLogger("morning-news.outages")


class OutageError(Exception):
    pass


class OutageState:
    ON = "on"
    OFF = "off"
    UNKNOWN = "unknown"  # no channels, no posts or the analysis failed


class Scope:
    GROUP = "group"
    CITY = "city"
    UNADDRESSED = "unaddressed"


class Kind:
    SCHEDULE = "schedule"
    EMERGENCY = "emergency"


class IntervalWhen:
    PAST = "past"
    NOW = "now"
    FUTURE = "future"


# Words of posts about each utility: ads, donations and other news never reach the AI.
TOPIC_RE = {
    Utility.POWER: re.compile(
        r"світл|свет|електр|электр|знеструм|обесточ|черг|очеред|груп|дтек|цек|енерг|энерг|відключ|отключ", re.I,
    ),
    Utility.WATER: re.compile(r"\bвод", re.I),
}
# Schedule posts: "Група 3.1" / "Черга 3.1" headings, each followed by "06:00 — 07:30" ranges.
GROUP_HEAD_RE = re.compile(
    r"(?<![\w.])(?:груп[аиіуы]?|групп[аыеу]?|підчерг[аиу]?|черг[аиу]?|подочеред[ьи]|очеред[ьи]|group|queue)"
    r"\s*[№#]?\s*(\d{1,2}(?:\.\d{1,2})?)(?![\d.])",
    re.I,
)
# "16.1 — Світла немає: …": a line starting with the group number (one digit after the dot, so "04.12" is no group).
BARE_GROUP_HEAD_RE = re.compile(r"^[^\w\d]{0,4}(\d{1,2}\.\d)(?![\d.:])")
GROUP_NUMBER_RE = re.compile(r"\d{1,2}(?:\.\d{1,2})?")
RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—]+\s*(\d{1,2}):(\d{2})")
# "Відновлення планується до 17:00": when the power of a group notice is promised back.
RESTORE_RE = re.compile(r"(?:відновл|восстановл|включ|увімкн|ввімкн)\w*[^\n]{0,40}?\bдо\s*(\d{1,2})[:.](\d{2})", re.I)
# A group notice posted this long after a schedule outage of the group ended still tells about that outage.
RESTORE_DELAY_MAX = timedelta(hours=3)
# A post is a schedule when it gives time ranges for at least this many groups.
SCHEDULE_MIN_GROUPS = 2
DATE_NUM_RE = re.compile(r"(?<![\d:.])(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?![\d:])")
MONTHS = {
    name: number
    for number, names in enumerate((
        "січня января january", "лютого февраля february", "березня марта march", "квітня апреля april",
        "травня мая may", "червня июня june", "липня июля july", "серпня августа august",
        "вересня сентября september", "жовтня октября october", "листопада ноября november",
        "грудня декабря december",
    ), 1)
    for name in names.split()
}
DATE_WORD_RE = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(MONTHS) + r")", re.I)
TOMORROW_RE = re.compile(r"завтра|tomorrow", re.I)
# Power companies the channels publish schedules of: the same group numbers mean different houses.
PROVIDERS = {"ДТЕК": re.compile(r"дтек|dtek", re.I), "ЦЕК": re.compile(r"(?<![\w])(?:цек|cek)(?!\w)", re.I)}
# Where the date of a schedule is looked for: its heading.
SCHEDULE_HEAD_LINES = 4
TIME_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})")
LOCAL_FORMAT = "%Y-%m-%d %H:%M"
# "Whoever has no power since 06:00+-": how far its start may be from the group's schedule outage.
UNADDRESSED_TOLERANCE = timedelta(minutes=30)
# An outage with no known end counts as going on for this long after it started or was last confirmed.
# Power comes back by the schedule even when no post says so; water is off while a post says it is
# (None: until a later post says it is back or the post falls out of the lookback).
OPEN_OUTAGE_MAX: dict[str, timedelta | None] = {Utility.POWER: timedelta(hours=12), Utility.WATER: None}
# A line found in this many posts of one channel is its footer (bot links, "subscribe"): dropped.
FOOTER_MIN_POSTS = 3
# Most specific first: the state shows the most specific reason of the outage.
SCOPE_ORDER = {scope: i for i, scope in enumerate(OUTAGE_SCOPES)}

_lock = asyncio.Lock()


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime | None
    scope: str
    kind: str
    note: str
    post: int | None
    confirmed: datetime | None = None  # time of the newest post that says the outage with no end still goes on


def parse_local(value: str | None) -> datetime | None:
    """"YYYY-MM-DD HH:MM" in the app time zone; 24:00 is midnight of the next day."""
    match = TIME_RE.search(value or "")
    if not match:
        return None
    year, month, day, hour, minute = (int(x) for x in match.groups())
    extra = timedelta(0)
    if hour == 24 and minute == 0:
        hour, extra = 0, timedelta(days=1)
    try:
        return datetime(year, month, day, hour, minute, tzinfo=settings.timezone) + extra
    except ValueError:
        return None


def parse_intervals(raw: list | None) -> list[Interval]:
    result = []
    for row in raw or []:
        if not isinstance(row, dict):
            continue
        start = parse_local(row.get("start"))
        if start is None:
            continue
        end = parse_local(row.get("end"))
        if end is not None and end <= start:
            end += timedelta(days=1)  # "22:00 — 00:00" written with the same date
            if end <= start:
                end = None
        post = row.get("post")
        result.append(Interval(
            start=start,
            end=end,
            scope=row.get("scope") if row.get("scope") in OUTAGE_SCOPES else Scope.CITY,
            kind=row.get("kind") if row.get("kind") in OUTAGE_KINDS else OUTAGE_KINDS[0],
            note=str(row.get("note") or "").strip(),
            post=post if isinstance(post, int) else None,
            confirmed=parse_local(row.get("confirmed")),
        ))
    # The same outage told by several posts comes once. Outages with no known end are the same
    # ongoing outage confirmed again: the newest confirmation is kept.
    unique = {(i.start, i.end, i.scope, i.kind): i for i in reversed(result) if i.end is not None}
    ongoing: dict[tuple[str, str], Interval] = {}
    for i in result:
        if i.end is None and ((i.scope, i.kind) not in ongoing or ongoing[(i.scope, i.kind)].start < i.start):
            ongoing[(i.scope, i.kind)] = i
    ongoing = {
        key: replace(kept, confirmed=max(
            (i.confirmed or i.start for i in result if i.end is None and (i.scope, i.kind) == key), default=None,
        ))
        for key, kept in ongoing.items()
    }
    # One outage told for the house by one post and for the group by another comes once, as the most specific.
    same: dict[tuple, Interval] = {}
    for i in [*unique.values(), *ongoing.values()]:
        key = (i.start, i.end, i.kind)
        if key not in same or SCOPE_ORDER[i.scope] < SCOPE_ORDER[same[key].scope]:
            same[key] = i
    return sorted(same.values(), key=lambda i: (i.start, i.end or i.start))


def _going_on(interval: Interval, now: datetime, open_max: timedelta | None) -> bool:
    if interval.start > now:
        return False
    if interval.end is None:
        return open_max is None or now - max(interval.start, interval.confirmed or interval.start) <= open_max
    return now < interval.end


def current_state(intervals: list[Interval], now: datetime, utility: str = Utility.POWER) -> dict:
    """Off now (since when, until when, why) or on (and the next outage)."""
    current = [i for i in intervals if _going_on(i, now, OPEN_OUTAGE_MAX[utility])]
    if current:
        # Back-to-back outages (schedule, then emergency) are one outage for the user.
        end: datetime | None = max(i.end for i in current) if all(i.end for i in current) else None
        while end is not None:
            following = [i for i in intervals if i.start <= end and (i.end is None or i.end > end)]
            if not following:
                break
            end = None if any(i.end is None for i in following) else max(i.end for i in following)
        cause = min(current, key=lambda i: SCOPE_ORDER[i.scope])
        return {
            "state": OutageState.OFF,
            "since": min(i.start for i in current).isoformat(),
            "expected_on": end.isoformat() if end else None,
            "scope": cause.scope,
            "kind": cause.kind,
            "note": cause.note,
        }
    upcoming = [i for i in intervals if i.start > now]
    following = upcoming[0] if upcoming else None
    return {
        "state": OutageState.ON,
        "next_off": following.start.isoformat() if following else None,
        "next_on": following.end.isoformat() if following and following.end else None,
        "next_scope": following.scope if following else None,
    }


def _when(interval: Interval, now: datetime, utility: str) -> str:
    if _going_on(interval, now, OPEN_OUTAGE_MAX[utility]):
        return IntervalWhen.NOW
    return IntervalWhen.FUTURE if interval.start > now else IntervalWhen.PAST


def utility_view(part: dict | None, now: datetime, utility: str = Utility.POWER) -> dict:
    """Dashboard card of one utility from the stored analysis."""
    if not part or not part.get("configured"):
        return {"configured": False, "state": OutageState.UNKNOWN}
    view = {key: value for key, value in part.items() if key != "outages"}
    if part.get("error") or not part.get("posts"):
        return {**view, "state": OutageState.UNKNOWN, "outages": []}
    intervals = parse_intervals(part.get("outages"))
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    view["outages"] = [
        {
            "start": i.start.isoformat(),
            "end": i.end.isoformat() if i.end else None,
            "scope": i.scope,
            "kind": i.kind,
            "note": i.note,
            "post": i.post,
            "when": _when(i, now, utility),
        }
        for i in intervals
        if i.end is None or i.end > today  # yesterday's schedule says nothing about now
    ]
    return {**view, **current_state(intervals, now, utility)}


def report_view(now: datetime | None = None) -> dict:
    now = now or datetime.now(settings.timezone)
    raw = db.get_setting(SettingKey.OUTAGE_REPORT)
    report = json.loads(raw) if raw else {}
    return {
        "analyzed_at": report.get("analyzed_at"),
        "lookback_hours": report.get("lookback_hours"),
        "running": _lock.locked(),
        **{utility: utility_view(report.get(utility), now, utility) for utility in Utility.ALL},
    }


def off_now(now: datetime | None = None) -> list[str]:
    """Utilities that are off at the user's address right now, by the last analysis."""
    view = report_view(now)
    return [utility for utility in Utility.ALL if view[utility]["state"] == OutageState.OFF]


def provider_of(text: str | None) -> str:
    found = [name for name, pattern in PROVIDERS.items() if pattern.search(text or "")]
    return found[0] if len(found) == 1 else ""


def group_number(text: str | None) -> str:
    match = GROUP_NUMBER_RE.search(text or "")
    return match.group(0) if match else ""


def _schedule_date(text: str, posted: datetime) -> datetime:
    """Day a schedule is for: the date in its heading, "tomorrow", else the day it was posted.

    The heading ends at the first group line: "Група 1.1" is a group, not 1 January.
    """
    lines = []
    for line in text.splitlines()[:SCHEDULE_HEAD_LINES]:
        if GROUP_HEAD_RE.search(line) or BARE_GROUP_HEAD_RE.search(line):
            break
        lines.append(line)
    head = "\n".join(lines)
    day = month = None
    if match := DATE_WORD_RE.search(head):
        day, month = int(match.group(1)), MONTHS[match.group(2).lower()]
    elif match := DATE_NUM_RE.search(head):
        day, month = int(match.group(1)), int(match.group(2))
    elif TOMORROW_RE.search(head):
        return (posted + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if day is None:
        return posted.replace(hour=0, minute=0, second=0, microsecond=0)
    year = posted.year + (1 if month < posted.month - 6 else 0)  # a January schedule posted in December
    try:
        return posted.replace(year=year, month=month, day=day, hour=0, minute=0, second=0, microsecond=0)
    except ValueError:
        return posted.replace(hour=0, minute=0, second=0, microsecond=0)


def schedule_ranges(text: str) -> dict[str, list[tuple[str, str]]]:
    """{group: [("06:00", "07:30"), …]} of a schedule post; empty if the post is not a schedule."""
    groups: dict[str, list[tuple[str, str]]] = {}
    current = None
    for line in text.splitlines():
        head = GROUP_HEAD_RE.search(line) or BARE_GROUP_HEAD_RE.search(line)
        if head:
            current = head.group(1)
            line = line[head.end():]
        if current is None:
            continue
        for h1, m1, h2, m2 in RANGE_RE.findall(line):
            groups.setdefault(current, []).append((f"{int(h1):02d}:{m1}", f"{int(h2):02d}:{m2}"))
    return groups if len(groups) >= SCHEDULE_MIN_GROUPS else {}


def parse_schedules(posts: list[dict], group: str, provider: str) -> list[dict]:
    """Outage intervals of the group from schedule posts, as the AI writes them; the newest schedule of a day wins.

    Posts have `full` (whole text), `posted_at`, `link`. With several companies' schedules and no
    known company the group is ambiguous: nothing is returned, the AI answer is kept.
    """
    if not group:
        return []
    found: dict[tuple[str, str], dict] = {}  # (company, day) -> the newest schedule
    for post in posts:
        ranges = schedule_ranges(post["full"]).get(group)
        if not ranges:
            continue
        posted = datetime.fromisoformat(post["posted_at"]).astimezone(settings.timezone)
        day = _schedule_date(post["full"], posted)
        key = (provider_of(post["full"]), day.strftime("%Y-%m-%d"))
        if key not in found or found[key]["posted_at"] < post["posted_at"]:
            found[key] = {"posted_at": post["posted_at"], "post": post, "day": day, "ranges": ranges}
    companies = {company for company, _ in found}
    if provider:
        chosen = [s for (company, _), s in found.items() if company == provider]
    elif len(companies) <= 1:
        chosen = list(found.values())
    else:
        return []
    result = []
    for schedule in chosen:
        company = provider_of(schedule["post"]["full"])
        for start, end in schedule["ranges"]:
            day = schedule["day"].strftime("%Y-%m-%d")
            result.append({
                "start": f"{day} {start}",
                "end": f"{day} {end}",
                "scope": Scope.GROUP,
                "kind": Kind.SCHEDULE,
                "note": t("outage.schedule_note", company=company, group=group).strip(),
                "link": schedule["post"]["link"],
            })
    return result


def group_notices(posts: list[dict], group: str, provider: str, schedule: list[dict]) -> list[dict]:
    """Outages of the group from notices that are not schedules: "Група 16.1 де ще немає відновлення, до 17:00".

    The outage goes on from the schedule outage the notice came during or soon after (the power never came back),
    otherwise from the post time, to the promised time.
    """
    if not group:
        return []
    number_re = re.compile(rf"(?<![\d.]){re.escape(group)}(?![\d])")
    ranges = [(parse_local(o["start"]), parse_local(o["end"])) for o in schedule]
    ranges = [(start, end if end > start else end + timedelta(days=1)) for start, end in ranges if start and end]
    result = []
    for post in posts:
        text = post["full"]
        restore = RESTORE_RE.search(text)
        if not restore or schedule_ranges(text) or not GROUP_HEAD_RE.search(text) or not number_re.search(text):
            continue
        company = provider_of(text)
        if provider and company and company != provider:
            continue
        posted = datetime.fromisoformat(post["posted_at"]).astimezone(settings.timezone).replace(second=0, microsecond=0)
        hour, minute = int(restore.group(1)), int(restore.group(2))
        if hour > 24 or minute > 59:
            continue
        end = posted.replace(hour=0, minute=0) + timedelta(hours=hour, minutes=minute)
        if end <= posted:
            end += timedelta(days=1)
        start = max((s for s, e in ranges if s <= posted <= e + RESTORE_DELAY_MAX), default=posted)
        result.append({
            "start": start.strftime(LOCAL_FORMAT),
            "end": end.strftime(LOCAL_FORMAT),
            "scope": Scope.GROUP,
            "kind": Kind.EMERGENCY,
            "note": t("outage.notice_note", group=group, time=end.strftime("%H:%M")),
            "link": post["link"],
        })
    return result


def merge_schedule(outages: list[dict], schedule: list[dict], posts: dict[int, dict]) -> list[dict]:
    """The AI outages with its schedule intervals replaced by the schedule read from the posts.

    `posts` are the posts sent to the AI by number. A "schedule" interval the AI took from a post that is
    not a schedule ("group 16.1, no power yet, back by 17:00") is a delay of the schedule: it is kept as an
    emergency outage, otherwise the state would say the power is on.
    """
    result = list(schedule)
    for o in outages:
        if o.get("kind") != Kind.SCHEDULE:
            result.append(o)
            continue
        post = posts.get(o.get("post"))
        if post and not schedule_ranges(post["full"]):
            result.append({**o, "kind": Kind.EMERGENCY})
    return result


def resolve_unaddressed(outages: list[dict]) -> list[dict]:
    """"Whoever has no power now" messages concern the user when their group schedule has an outage then.

    Such a message is kept as the group's outage if a schedule outage of the group covers its start
    (UNADDRESSED_TOLERANCE either way: these times are approximate), otherwise it is dropped.
    """
    schedule = [
        (start, end)
        for o in outages
        if o.get("kind") == Kind.SCHEDULE and o.get("scope") == Scope.GROUP
        for start, end in [(parse_local(o.get("start")), parse_local(o.get("end")))]
        if start and end
    ]
    schedule = [(start, end if end > start else end + timedelta(days=1)) for start, end in schedule]
    result = []
    for o in outages:
        if o.get("scope") != Scope.UNADDRESSED:
            result.append(o)
            continue
        start = parse_local(o.get("start"))
        if start and any(s - UNADDRESSED_TOLERANCE <= start < e + UNADDRESSED_TOLERANCE for s, e in schedule):
            result.append({**o, "scope": Scope.GROUP})
    return result


def schedule_text(intervals: list[dict]) -> str:
    return "; ".join(f"{i['start']} — {i['end']}" for i in intervals)


def strip_footers(texts: list[str]) -> list[str]:
    """Drop lines repeated in many posts of one channel (bot links, "subscribe", signatures)."""
    counts = Counter(line for text in texts for line in {line.strip() for line in text.splitlines()} if line)
    footer = {line for line, n in counts.items() if n >= FOOTER_MIN_POSTS}
    return ["\n".join(line for line in text.splitlines() if line.strip() not in footer).strip() for text in texts]


async def _collect(telegram: TelegramService, channels: list[dict], utility: str,
                   since: datetime, until: datetime) -> list[dict]:
    """Posts about the utility, newest first, as the AI gets them."""
    per_channel = await asyncio.gather(*(telegram.fetch_posts(ch, since, until) for ch in channels))
    posts = []
    for channel, found in zip(channels, per_channel):
        texts = strip_footers([post.text_plain or "" for post in found])
        for post, text in zip(found, texts):
            if not text or not TOPIC_RE[utility].search(text):
                continue
            posts.append({
                "channel": channel["title"],
                "time": post.posted_at.astimezone(settings.timezone).strftime(LOCAL_FORMAT),
                "posted_at": post.posted_at.isoformat(),
                "link": post.link,
                "full": text,
                "text": text[:settings.outage_post_chars],
            })
    posts.sort(key=lambda p: p["posted_at"], reverse=True)
    return posts


async def _analyze_utility(telegram: TelegramService, llm: LLMService, utility: str, profile: str,
                           group: str | None, now: datetime) -> dict:
    channels = db.query("SELECT * FROM outage_channels WHERE utility = ? ORDER BY id", (utility,))
    if not channels:
        return {"configured": False}
    part: dict = {"configured": True, "channels": len(channels), "posts": 0, "user_group": group}
    try:
        posts = await _collect(telegram, channels, utility, now - timedelta(hours=settings.outage_lookback_hours), now)
        if not posts:
            return part
        # The schedule of a known group is read from the posts exactly; the AI only takes it into account.
        schedule = parse_schedules(posts, group_number(group), provider_of(group)) if group else []
        answer, sent = await llm.analyze_outages(
            utility, profile, group, f"{now.strftime(LOCAL_FORMAT)} ({now.strftime('%A')})", posts,
            schedule_text(schedule) if schedule else None,
        )
    except (TelegramError, LLMError) as e:
        log.warning("%s outage analysis failed: %s", utility, e)
        return {**part, "error": str(e)}
    text = lambda key: str(answer.get(key) or "").strip()  # noqa: E731
    found_group = text("group") or group or ""
    provider = provider_of(group) or provider_of(text("provider"))
    if utility == Utility.POWER and not schedule and found_group:
        schedule = parse_schedules(posts, group_number(found_group), provider)
    outages = [o for o in answer.get("outages") or [] if isinstance(o, dict)]
    by_number = {post["n"]: post for post in sent}
    if schedule:
        outages = merge_schedule(outages, schedule, by_number)
    if utility == Utility.POWER:
        # Group notices are read from the posts exactly: what the AI made of them is dropped.
        notices = group_notices(posts, group_number(found_group), provider, schedule)
        noticed = {o["link"] for o in notices}
        outages = [o for o in outages if by_number.get(o.get("post"), {}).get("link") not in noticed] + notices
    outages = resolve_unaddressed(outages)
    # An outage with no end goes on while posts confirm it: the time of its post says when it was last confirmed.
    outages = [
        {**o, "confirmed": by_number[o["post"]]["time"]} if not o.get("end") and o.get("post") in by_number else o
        for o in outages
    ]
    by_link = {post["link"]: post for post in posts}
    links = [by_number[n]["link"] for n in answer.get("source_posts") or [] if n in by_number]
    links += [by_number[o["post"]]["link"] for o in outages if o.get("post") in by_number]
    links += [o["link"] for o in outages if o.get("link") in by_link]
    sources = sorted({by_link[link]["posted_at"]: by_link[link] for link in links}.values(), key=lambda p: p["posted_at"])
    return {
        **part,
        "posts": len(sent),
        "city": text("city"),
        "district": text("district"),
        "provider": provider or text("provider"),
        "group": found_group,
        "group_reason": text("group_reason"),
        "summary": text("summary"),
        "outages": outages,
        "sources": [{key: post[key] for key in ("channel", "time", "link")} for post in sources],
    }


async def analyze(telegram: TelegramService, llm: LLMService) -> dict:
    profile = user_profile() or ""
    if not address():
        raise OutageError(t("outage.no_address"))
    if not db.query_one("SELECT id FROM outage_channels LIMIT 1"):
        raise OutageError(t("outage.no_channels"))
    if _lock.locked():
        raise OutageError(t("outage.running"))
    async with _lock:
        group = (db.get_setting(SettingKey.OUTAGE_GROUP) or "").strip() or None
        now = datetime.now(settings.timezone)
        report: dict = {"analyzed_at": now.isoformat(), "lookback_hours": settings.outage_lookback_hours}
        # One after another: both prompts are long and the model context is shared between parallel requests.
        for utility in Utility.ALL:
            report[utility] = await _analyze_utility(
                telegram, llm, utility, profile, group if utility == Utility.POWER else None, now,
            )
        db.set_setting(SettingKey.OUTAGE_REPORT, json.dumps(report, ensure_ascii=False))
    return report_view()
