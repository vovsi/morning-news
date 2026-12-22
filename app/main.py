"""Morning News — FastAPI application: REST API, progress stream (SSE) and static UI."""
import asyncio
import json
import logging
import re
import shutil
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import archive, chats, db, feedback, morning, outages, profile as user_info, scout, taste, watch, weekly
from .config import settings
from .db import (
    ChannelState, Decision, DigestStatus, FastFilter, FilterSystem, ItemRestored, Mark, PeerKind, RuleKind, RuleState,
    SettingKey, Utility,
)
from .digest import DigestError, DigestRunner, item_text, plain_text
from .i18n import HEADER as LANG_HEADER, get_lang, set_lang, t
from .llm import LLMError, LLMService, highlights_prompt_version
from .telegram import MESSAGE_LINK_RE, TelegramError, TelegramService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("morning-news.api")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

telegram = TelegramService()
llm = LLMService()
runner = DigestRunner(telegram, llm)
weekly_runner = weekly.WeeklyRunner(llm, telegram)
chats_runner = chats.ChatsRunner(llm, telegram)
watch_runner = watch.WatchRunner(llm)
morning_runner = morning.MorningRunner(runner, weekly_runner, chats_runner, watch_runner, telegram, llm)
model_scout = scout.ModelScout()


async def scout_check() -> dict:
    """Check Hugging Face for new models against the model in use and the models LM Studio already has."""
    try:
        local = [m["id"] for m in await llm.models()]
        current = await llm.current_model()
    except LLMError:
        local, current = [], db.get_setting(SettingKey.LLM_MODEL) or settings.lmstudio_model or None
    return await model_scout.check(current, local)


async def scout_loop() -> None:
    """Background: a new model check once in MODEL_SCOUT_INTERVAL_DAYS."""
    while True:
        try:
            if model_scout.due() and not model_scout.running:
                await scout_check()
        except Exception:  # the loop must survive anything, the next wake-up tries again
            log.exception("model scout loop")
        await asyncio.sleep(scout.LOOP_SLEEP_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect()
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    scout_task = asyncio.create_task(scout_loop())
    yield
    scout_task.cancel()
    await model_scout.close()
    await runner.cancel()
    await morning_runner.cancel()
    await watch_runner.cancel()
    await telegram.disconnect()
    await llm.close()
    db.close()


async def request_language(x_lang: str | None = Header(None, alias=LANG_HEADER)) -> None:
    """UI language of the request: translates error messages and LLM-written rules."""
    set_lang(x_lang)


app = FastAPI(title="Morning News", version="1.0", lifespan=lifespan, dependencies=[Depends(request_language)])


@app.exception_handler(TelegramError)
@app.exception_handler(LLMError)
@app.exception_handler(DigestError)
@app.exception_handler(outages.OutageError)
@app.exception_handler(weekly.WeeklyError)
@app.exception_handler(chats.ChatsError)
@app.exception_handler(watch.WatchError)
async def known_error_handler(_: Request, exc: Exception):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ---------- request models ----------

class PhoneIn(BaseModel):
    phone: str | None = None


class CodeIn(BaseModel):
    code: str


class PasswordIn(BaseModel):
    password: str


class ChannelIn(BaseModel):
    ref: str | None = None
    tg_id: int | None = None


class ChannelPatch(BaseModel):
    enabled: bool


class FilterIn(BaseModel):
    text: str


class FilterPatch(BaseModel):
    rule: str


class MergeGroupIn(BaseModel):
    rule_ids: list[int]
    rule: str


class MergeApplyIn(BaseModel):
    groups: list[MergeGroupIn]


class FilterActiveIn(BaseModel):
    active: bool


class SuggestRuleIn(BaseModel):
    kind: str


class RuleFromItemIn(BaseModel):
    item_id: int
    kind: str
    text: str
    # Extend this existing rule with `text` instead of creating a new one.
    extend_rule_id: int | None = None


class HideItemIn(BaseModel):
    rule_id: int


class NotRelevantIn(BaseModel):
    rule_id: int
    note: str


class UnhideItemIn(BaseModel):
    # Put the questionnaire's "not interested" answer back as it was before "not relevant" added a line to it.
    previous_profile: str | None = None


class UndoRuleIn(BaseModel):
    item_id: int
    # The rule was extended, not created: put this text back instead of deleting the rule.
    previous_rule: str | None = None


class SeenIn(BaseModel):
    item_ids: list[int]


class RefilterIn(BaseModel):
    item_ids: list[int]


class HighlightsIn(BaseModel):
    item_ids: list[int]


class MarkIn(BaseModel):
    # disliked, liked, opened; empty = take the mark back.
    mark: str | None = None


class FilterSystemIn(BaseModel):
    # 1.0, 2.0, 3.0, 4.0. Empty = kept.
    system: str | None = None
    # News a day the learning systems show. Empty = kept.
    news_per_day: int | None = None


class QuestionnaireIn(BaseModel):
    answers: dict[str, dict]


class FastFilterIn(BaseModel):
    enabled: bool


class ModelIn(BaseModel):
    model: str | None = None


class ScoutRamIn(BaseModel):
    # GB; empty = MODEL_SCOUT_MAX_GB from .env.
    ram_gb: float | None = None


class ScoutDismissIn(BaseModel):
    model_id: str


class OutageChannelIn(BaseModel):
    utility: str
    ref: str | None = None
    tg_id: int | None = None


class OutageGroupIn(BaseModel):
    group: str = ""


class ChatSourceIn(BaseModel):
    ref: str | None = None
    tg_id: int | None = None
    peer_kind: str | None = None


class ChatsBuildIn(BaseModel):
    # Hours back from now; empty = since the end of the last report.
    hours: int | None = None


class WatchIn(BaseModel):
    text: str


class WatchCheckIn(BaseModel):
    # Empty = check everything.
    item_id: int | None = None


class MorningSettingsIn(BaseModel):
    enabled: bool
    # Local time HH:MM: the run starts on the first unlock of the Mac after it.
    time: str
    # Steps to run: digest (the feed), weekly (the digest of a period), outages, chats, watch. Empty = kept.
    steps: list[str] | None = None
    # Period of the weekly step: yesterday, since_yesterday (up to now), 3d, 7d, 30d (full days up to yesterday), this_week, last_week. Empty = kept.
    weekly_period: str | None = None


class MorningRunIn(BaseModel):
    # Run now: ignore "turned off", "already ran today" and the time (the "Run now" button).
    force: bool = False


class DigestStartIn(BaseModel):
    # Used only for channels never fetched before (first run / newly added).
    first_since: datetime | None = None
    # A past period (local days, inclusive) instead of "since the last fetch": watermarks are kept.
    date_from: date | None = None
    date_to: date | None = None


# ---------- status ----------

@app.get("/api/status", summary="Overall status of Telegram, LM Studio and data")
async def status():
    tg, model = await asyncio.gather(telegram.status(), llm.status())
    watermarks = [row["fetched_until"] for row in db.query(
        "SELECT fetched_until FROM channels WHERE enabled = ?", (ChannelState.ENABLED,),
    )]
    fetched = [w for w in watermarks if w]
    return {
        "next_period": {
            "since": min(fetched) if fetched else None,
            "has_unfetched": len(fetched) < len(watermarks),
        },
        "telegram": tg,
        "llm": model,
        "channels": db.query_one("SELECT COUNT(*) AS n FROM channels")["n"],
        "filters": db.query_one("SELECT COUNT(*) AS n FROM filters")["n"],
        "digest": runner.state.snapshot(),
        "filter_system": taste.system(),
        "watch_unseen": watch.unseen_count(),
        "news_unseen": unseen_news(),
        "outages_off": outages.off_now(),
    }


# ---------- telegram auth ----------

@app.get("/api/telegram/status", summary="Telegram connection status")
async def telegram_status():
    return await telegram.status()


@app.post("/api/telegram/send_code", summary="Request a login code from Telegram")
async def telegram_send_code(body: PhoneIn):
    await telegram.send_code(body.phone)
    return {"ok": True}


@app.post("/api/telegram/sign_in", summary="Sign in with the received code")
async def telegram_sign_in(body: CodeIn):
    return await telegram.sign_in(body.code)


@app.post("/api/telegram/password", summary="Finish sign in with 2FA password")
async def telegram_password(body: PasswordIn):
    await telegram.sign_in_password(body.password)
    return {"ok": True}


@app.post("/api/telegram/logout", summary="Log out and delete the Telegram session")
async def telegram_logout():
    await telegram.logout()
    return {"ok": True}


@app.get("/api/telegram/dialogs", summary="Channels and groups the account is subscribed to")
async def telegram_dialogs():
    added = {row["tg_id"] for row in db.query("SELECT tg_id FROM channels")}
    return [{**d, "added": d["tg_id"] in added} for d in await telegram.dialogs()]


# ---------- channels ----------

@app.get("/api/channels", summary="Configured source channels")
async def channels_list():
    return db.query("SELECT * FROM channels ORDER BY title COLLATE NOCASE")


RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


@app.get("/api/video", summary="Stream a channel video from Telegram (nothing is saved), with Range support")
async def video_stream(link: str = Query(description="Link to the video's message: t.me/<username>/<id> or t.me/c/<id>/<id>"),
                       range_header: str | None = Header(default=None, alias="Range")):
    found = MESSAGE_LINK_RE.match(link.strip())
    if not found:
        raise HTTPException(400, t("tg.no_video"))
    tg_id, username, message_id = found.groups()
    # Only channels of the app: the link must not open any chat of the account.
    channel = (
        db.query_one("SELECT * FROM channels WHERE tg_id = ?", (int(tg_id),)) if tg_id
        else db.query_one("SELECT * FROM channels WHERE username = ? COLLATE NOCASE", (username,))
    )
    if channel is None:
        raise HTTPException(404, t("tg.no_video"))
    msg = await telegram.video_message(channel, int(message_id))
    size = msg.document.size
    start, end = 0, size - 1
    ranged = RANGE_RE.match(range_header.strip()) if range_header else None
    if ranged and ranged.group(1):
        start = int(ranged.group(1))
        end = min(int(ranged.group(2)), size - 1) if ranged.group(2) else size - 1
    elif ranged and ranged.group(2):  # suffix range: the last N bytes
        start = max(size - int(ranged.group(2)), 0)
    if start > end or start >= size:
        return JSONResponse(status_code=416, content={}, headers={"Content-Range": f"bytes */{size}"})
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Cache-Control": "private, max-age=3600",
    }
    if ranged:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        telegram.stream_video(msg, start, end),
        status_code=206 if ranged else 200,
        media_type=msg.document.mime_type or "video/mp4",
        headers=headers,
    )


@app.post("/api/channels", summary="Add a channel by @username, link or Telegram id")
async def channels_add(body: ChannelIn):
    if not body.ref and not body.tg_id:
        raise HTTPException(400, t("api.channel_required"))
    info = await telegram.resolve(body.ref, body.tg_id)
    if db.query_one("SELECT id FROM channels WHERE tg_id = ?", (info["tg_id"],)):
        raise HTTPException(400, t("api.channel_exists", title=info["title"]))
    channel_id = db.execute(
        "INSERT INTO channels(tg_id, username, title, avatar, enabled, created_at) VALUES(?, ?, ?, ?, ?, ?)",
        (info["tg_id"], info["username"], info["title"], info["avatar"], ChannelState.ENABLED, db.now_iso()),
    )
    return db.query_one("SELECT * FROM channels WHERE id = ?", (channel_id,))


@app.patch("/api/channels/{channel_id}", summary="Enable or disable a channel")
async def channels_patch(channel_id: int, body: ChannelPatch):
    state = ChannelState.ENABLED if body.enabled else ChannelState.DISABLED
    db.execute("UPDATE channels SET enabled = ? WHERE id = ?", (state, channel_id))
    return db.query_one("SELECT * FROM channels WHERE id = ?", (channel_id,))


@app.delete("/api/channels/{channel_id}", summary="Remove a channel")
async def channels_delete(channel_id: int):
    db.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    return {"ok": True}


# ---------- filters (preferences) ----------

def _rule_row(row: dict | None) -> dict | None:
    if row is not None:
        row["needs_review"] = row["false_hides"] >= settings.rule_false_hides_warn
    return row


def _get_rule(filter_id: int) -> dict:
    rule = _rule_row(db.query_one("SELECT * FROM filters WHERE id = ?", (filter_id,)))
    if rule is None:
        raise HTTPException(404, t("api.rule_not_found"))
    return rule


@app.get("/api/filters", summary="News filter rules with statistics")
async def filters_list():
    return [_rule_row(row) for row in db.query("SELECT * FROM filters ORDER BY id")]


@app.post("/api/filters", summary="Turn a free-text preference into a filter rule via LLM")
async def filters_add(body: FilterIn):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, t("api.preference_required"))
    rule = await llm.summarize_preference(text)
    filter_id = db.execute(
        "INSERT INTO filters(source_text, rule, created_at) VALUES(?, ?, ?)",
        (text, rule, db.now_iso()),
    )
    return _get_rule(filter_id)


@app.get("/api/filters/{filter_id}", summary="One filter rule with statistics")
async def filters_get(filter_id: int):
    return _get_rule(filter_id)


@app.put("/api/filters/{filter_id}", summary="Edit a filter rule manually")
async def filters_update(filter_id: int, body: FilterPatch):
    rule = body.rule.strip()
    if not rule:
        raise HTTPException(400, t("api.rule_empty"))
    # The rule was reworded — previous "Wrongly hidden" no longer apply to it.
    db.execute("UPDATE filters SET rule = ?, false_hides = 0 WHERE id = ?", (rule, filter_id))
    return _get_rule(filter_id)


@app.patch("/api/filters/{filter_id}", summary="Enable or disable a filter rule")
async def filters_set_active(filter_id: int, body: FilterActiveIn):
    state = RuleState.ACTIVE if body.active else RuleState.INACTIVE
    db.execute("UPDATE filters SET active = ? WHERE id = ?", (state, filter_id))
    return _get_rule(filter_id)


@app.post("/api/filters/merge/preview", summary="Ask LLM which active rules overlap and how to merge them")
async def filters_merge_preview():
    """Nothing is changed: the user reviews the groups and applies them with /api/filters/merge/apply."""
    rules = db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))
    if len(rules) < 2:
        raise HTTPException(400, t("api.merge_too_few"))
    texts = {rule["id"]: rule["rule"] for rule in rules}
    groups = await llm.merge_rules(rules)
    for group in groups:
        group["sources"] = [{"id": i, "rule": texts[i]} for i in group["rule_ids"]]
    merged = sum(len(group["rule_ids"]) for group in groups)
    return {"before": len(rules), "after": len(rules) - merged + len(groups), "groups": groups}


@app.post("/api/filters/merge/apply", summary="Replace each group of rules with one merged rule")
async def filters_merge_apply(body: MergeApplyIn):
    """Statistics are summed, news hidden by the old rules now point to the merged one."""
    if runner.running:
        raise HTTPException(400, t("api.digest_busy"))
    used: set[int] = set()
    created = []
    for group in body.groups:
        text = group.rule.strip()
        ids = [i for i in dict.fromkeys(group.rule_ids) if i not in used]
        if not text or len(ids) < 2:
            continue
        marks = ",".join("?" * len(ids))
        old = db.query(f"SELECT * FROM filters WHERE id IN ({marks}) ORDER BY id", tuple(ids))
        if len(old) < 2:
            continue
        used.update(rule["id"] for rule in old)
        kinds = {rule["kind"] for rule in old}
        filter_id = db.execute(
            "INSERT INTO filters(source_text, rule, created_at, kind, active, hits, false_hides) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (
                "\n".join(rule["rule"] for rule in old),
                text,
                db.now_iso(),
                kinds.pop() if len(kinds) == 1 else RuleKind.MANUAL,
                RuleState.ACTIVE,
                sum(rule["hits"] for rule in old),
                sum(rule["false_hides"] for rule in old),
            ),
        )
        old_ids = tuple(rule["id"] for rule in old)
        old_marks = ",".join("?" * len(old_ids))
        db.execute(
            f"UPDATE digest_items SET rule_id = ?, reason = ? WHERE rule_id IN ({old_marks})",
            (filter_id, text, *old_ids),
        )
        db.execute(f"DELETE FROM filters WHERE id IN ({old_marks})", old_ids)
        created.append(filter_id)
    if not created:
        raise HTTPException(400, t("api.merge_nothing"))
    return {"created": created}


@app.delete("/api/filters/{filter_id}", summary="Delete a filter rule and bring back the items it hid")
async def filters_delete(filter_id: int):
    db.execute("DELETE FROM filters WHERE id = ?", (filter_id,))
    db.show_items_without_rule()
    return {"ok": True}


# ---------- "Don't show similar" ----------

def _get_item(item_id: int) -> dict:
    item = db.query_one("SELECT * FROM digest_items WHERE id = ?", (item_id,))
    if item is None:
        raise HTTPException(404, t("api.item_not_found"))
    return item


def _check_kind(kind: str) -> None:
    if kind not in RuleKind.FROM_ITEM:
        raise HTTPException(400, t("api.rule_kind_unknown"))


def _set_item_decision(item: dict, decision: str, rule_id: int | None, reason: str | None,
                       restored: int = ItemRestored.NO) -> None:
    """Move an item between feed and hidden block, keeping digest counters in sync."""
    db.execute(
        "UPDATE digest_items SET decision = ?, rule_id = ?, reason = ?, restored = ? WHERE id = ?",
        (decision, rule_id, reason, restored, item["id"]),
    )
    if decision != item["decision"]:
        delta = 1 if decision == Decision.HIDE else -1
        db.execute(
            "UPDATE digests SET hidden = hidden + ?, shown = shown - ? WHERE id = ?",
            (delta, delta, item["digest_id"]),
        )


def _active_rules() -> list[dict]:
    return db.query("SELECT id, rule FROM filters WHERE active = ? ORDER BY id", (RuleState.ACTIVE,))


async def _diagnose(item: dict, rules: list[dict], profile: str | None) -> feedback.Diagnosis | None:
    """Why the item is in the feed; None if there are no rules or the LLM failed."""
    if not rules:
        return None
    try:
        verdict = await llm.decide(item_text(item), item["channel_title"], rules, profile)
    except LLMError as e:
        log.warning("diagnosis of item %s skipped: %s", item["id"], e)
        return None
    return feedback.diagnose(verdict, rules)


@app.post("/api/items/{item_id}/suggest_rule", summary="Find out why the item is in the feed and suggest a fix")
async def items_suggest_rule(item_id: int, body: SuggestRuleIn):
    _check_kind(body.kind)
    item = _get_item(item_id)
    profile = user_info.user_profile()
    rules = _active_rules()
    diagnosis = await _diagnose(item, rules, profile)
    cause = None
    if diagnosis:
        cause = {
            "cause": diagnosis.cause,
            "rule": next((r for r in rules if r["id"] == diagnosis.rule_id), None),
            "rules": [r for r in rules if r["id"] in diagnosis.rule_ids],
            "reason": diagnosis.reason,
        }
    if diagnosis and diagnosis.cause == feedback.Cause.CAUGHT:
        # The rules already hide it: nothing to change, only hide it and filter the feed again.
        return {"kind": body.kind, "text": None, "similar": None, "diagnosis": cause, "profile_note": None}
    note = None
    if diagnosis and diagnosis.cause == feedback.Cause.RELEVANCE:
        try:
            note = await llm.not_relevant_note(item_text(item), item["channel_title"], profile, diagnosis.reason)
        except LLMError as e:
            log.warning("profile note for item %s skipped: %s", item_id, e)
    text = await llm.suggest_rule(body.kind, item_text(item), item["channel_title"], profile)
    similar = None
    try:
        found = await llm.similar_rule(text, rules)
    except LLMError as e:
        log.warning("similar rule check skipped: %s", e)  # a new rule is offered as before
        found = None
    if found:
        rule_id, extended = found
        similar = {"id": rule_id, "rule": next(r["rule"] for r in rules if r["id"] == rule_id), "extended": extended}
    return {"kind": body.kind, "text": text, "similar": similar, "diagnosis": cause, "profile_note": note}


async def _make_rule_catch(item: dict, rule_id: int) -> tuple[bool, bool]:
    """(caught, refined): check that the rule hides the item; if not, rewrite it once to cover the item."""
    text, channel = item_text(item), item["channel_title"]
    profile = user_info.user_profile()
    try:
        if await feedback.check(llm, text, channel, _active_rules(), profile, rule_id):
            return True, False
        refined = await llm.refine_rule(_get_rule(rule_id)["rule"], text, channel)
        db.execute("UPDATE filters SET rule = ? WHERE id = ?", (refined, rule_id))
        db.execute(
            "UPDATE digest_items SET reason = ? WHERE rule_id = ? AND decision = ?",
            (refined, rule_id, Decision.HIDE),
        )
        return await feedback.check(llm, text, channel, _active_rules(), profile, rule_id), True
    except LLMError as e:
        log.warning("rule %s not checked on item %s: %s", rule_id, item["id"], e)
        return False, False


@app.post("/api/items/{item_id}/summary", summary="Short LLM summary of a news item (cached)")
async def items_summary(item_id: int):
    item = _get_item(item_id)
    if item["summary"]:
        return {"item_id": item_id, "summary": item["summary"]}
    text = item_text(item)
    if not text:
        raise HTTPException(400, t("api.item_no_text"))
    summary = await llm.summarize_post(text, item["channel_title"])
    db.execute("UPDATE digest_items SET summary = ? WHERE id = ?", (summary, item_id))
    return {"item_id": item_id, "summary": summary}


@app.post("/api/items/{item_id}/translate", summary="LLM translation of a news item into the UI language (cached)")
async def items_translate(item_id: int):
    item = _get_item(item_id)
    lang = get_lang()
    if item["translation"] and item["translation_lang"] == lang:
        return {"item_id": item_id, "translation": item["translation"]}
    text = item_text(item)
    if not text:
        raise HTTPException(400, t("api.item_no_text"))
    translation = await llm.translate_post(text)
    db.execute(
        "UPDATE digest_items SET translation = ?, translation_lang = ? WHERE id = ?",
        (translation, lang, item_id),
    )
    return {"item_id": item_id, "translation": translation}


# LLM texts of archived news (the archive itself is append-only): by (news id, "summary" | language).
ARCHIVE_TEXTS_MAX = 500
archive_texts: dict[tuple[int, str], str] = {}


async def _archive_llm_text(news_id: int, key: str, make) -> str:
    cached = archive_texts.get((news_id, key))
    if cached:
        return cached
    row = db.query_one(
        "SELECT news_text(n.text_z) AS text, s.title FROM archive.news n "
        "JOIN archive.sources s ON s.id = n.source_id WHERE n.id = ?",
        (news_id,),
    )
    if not row:
        raise HTTPException(404, t("api.item_not_found"))
    if not (row["text"] or "").strip():
        raise HTTPException(400, t("api.item_no_text"))
    text = await make(row["text"], row["title"])
    if len(archive_texts) >= ARCHIVE_TEXTS_MAX:
        archive_texts.pop(next(iter(archive_texts)))
    archive_texts[(news_id, key)] = text
    return text


@app.post("/api/archive/news/{news_id}/summary", summary="Short LLM summary of an archived news (cached in memory)")
async def archive_news_summary(news_id: int):
    summary = await _archive_llm_text(news_id, "summary", lambda text, channel: llm.summarize_post(text, channel))
    return {"news_id": news_id, "summary": summary}


@app.post("/api/archive/news/{news_id}/translate", summary="LLM translation of an archived news into the UI language")
async def archive_news_translate(news_id: int):
    translation = await _archive_llm_text(news_id, get_lang(), lambda text, channel: llm.translate_post(text))
    return {"news_id": news_id, "translation": translation}


@app.post("/api/filters/from_item", summary="Save a rule created from a news item and hide that item")
async def filters_from_item(body: RuleFromItemIn):
    _check_kind(body.kind)
    text = body.text.strip()
    if not text:
        raise HTTPException(400, t("api.rule_empty"))
    item = _get_item(body.item_id)
    if body.extend_rule_id is not None:
        rule = _get_rule(body.extend_rule_id)
        db.execute("UPDATE filters SET rule = ?, hits = hits + 1 WHERE id = ?", (text, rule["id"]))
        _set_item_decision(item, Decision.HIDE, rule["id"], text)
        db.execute(
            "UPDATE digest_items SET reason = ? WHERE rule_id = ? AND decision = ?",
            (text, rule["id"], Decision.HIDE),
        )
        _mark(item, Mark.DISLIKED)
        caught, refined = await _make_rule_catch(item, rule["id"])
        return {
            "rule": _get_rule(rule["id"]), "item_id": item["id"], "previous_rule": rule["rule"],
            "caught": caught, "refined": refined,
        }
    snippet = item_text(item)[:160]
    filter_id = db.execute(
        "INSERT INTO filters(source_text, rule, created_at, kind, source_channel, active, hits) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (
            t("api.rule_source", channel=item["channel_title"], snippet=snippet),
            text,
            db.now_iso(),
            body.kind,
            item["channel_title"],
            RuleState.ACTIVE,
            1,  # it has just hidden this item
        ),
    )
    _set_item_decision(item, Decision.HIDE, filter_id, text)
    _mark(item, Mark.DISLIKED)
    caught, refined = await _make_rule_catch(item, filter_id)
    return {"rule": _get_rule(filter_id), "item_id": item["id"], "caught": caught, "refined": refined}


@app.post("/api/items/{item_id}/hide", summary="Hide an item by a rule that already covers it")
async def items_hide(item_id: int, body: HideItemIn):
    item = _get_item(item_id)
    rule = _get_rule(body.rule_id)
    _set_item_decision(item, Decision.HIDE, rule["id"], rule["rule"])
    _mark(item, Mark.DISLIKED)
    db.execute("UPDATE filters SET hits = hits + 1 WHERE id = ?", (rule["id"],))
    return {"item_id": item_id, "rule": rule}


@app.post("/api/items/{item_id}/not_relevant", summary="\"Doesn't concern me\": add a line to the questionnaire, hide the item")
async def items_not_relevant(item_id: int, body: NotRelevantIn):
    note = body.note.strip()
    if not note:
        raise HTTPException(400, t("api.rule_empty"))
    item = _get_item(item_id)
    rule = _get_rule(body.rule_id)
    previous = user_info.add_note(note)
    _set_item_decision(item, Decision.HIDE, rule["id"], rule["rule"])
    _mark(item, Mark.DISLIKED)
    db.execute("UPDATE filters SET hits = hits + 1 WHERE id = ?", (rule["id"],))
    try:
        caught = await feedback.check(
            llm, item_text(item), item["channel_title"], _active_rules(), user_info.user_profile(), rule["id"],
        )
    except LLMError as e:
        log.warning("profile note not checked on item %s: %s", item_id, e)
        caught = False
    return {"item_id": item_id, "rule": rule, "previous_profile": previous, "caught": caught}


@app.post("/api/items/{item_id}/unhide", summary="Undo \"hide\" / \"doesn't concern me\": bring the item back")
async def items_unhide(item_id: int, body: UnhideItemIn):
    item = _get_item(item_id)
    if item["rule_id"] is not None and item["decision"] == Decision.HIDE:
        db.execute("UPDATE filters SET hits = MAX(hits - 1, 0) WHERE id = ?", (item["rule_id"],))
    _set_item_decision(item, Decision.SHOW, None, None)
    taste.drop_mark(_item_system(item), item_id, seen=item["seen_at"] is not None)
    if body.previous_profile is not None:
        user_info.restore_notes(body.previous_profile)
    return {"ok": True}


@app.post("/api/filters/{filter_id}/undo", summary="Undo a just created rule and bring its item back")
async def filters_undo(filter_id: int, body: UndoRuleIn):
    item = _get_item(body.item_id)
    if item["rule_id"] == filter_id:
        _set_item_decision(item, Decision.SHOW, None, None)
        taste.drop_mark(_item_system(item), item["id"], seen=item["seen_at"] is not None)
    if body.previous_rule is not None:
        previous = body.previous_rule.strip()
        db.execute("UPDATE filters SET rule = ?, hits = MAX(hits - 1, 0) WHERE id = ?", (previous, filter_id))
        db.execute(
            "UPDATE digest_items SET reason = ? WHERE rule_id = ? AND decision = ?",
            (previous, filter_id, Decision.HIDE),
        )
        return {"ok": True}
    db.execute("DELETE FROM filters WHERE id = ?", (filter_id,))
    db.show_items_without_rule()
    return {"ok": True}


@app.post("/api/items/{item_id}/restore", summary="\"Wrongly hidden\": return the item to the feed")
async def items_restore(item_id: int):
    item = _get_item(item_id)
    if item["decision"] != Decision.HIDE:
        raise HTTPException(400, t("api.item_not_hidden"))
    _set_item_decision(item, Decision.SHOW, item["rule_id"], item["reason"], ItemRestored.YES)
    _mark(item, Mark.RESTORED)
    rule = None
    if item["rule_id"] is not None:
        db.execute("UPDATE filters SET false_hides = false_hides + 1 WHERE id = ?", (item["rule_id"],))
        rule = _rule_row(db.query_one("SELECT * FROM filters WHERE id = ?", (item["rule_id"],)))
    return {"item_id": item_id, "rule": rule}


@app.post("/api/items/seen", summary="Mark items as seen: they are not shown in the feed after reload")
async def items_seen(body: SeenIn):
    ids = list(dict.fromkeys(body.item_ids))[:500]
    if ids:
        marks = ",".join("?" * len(ids))
        db.execute(
            f"UPDATE digest_items SET seen_at = ? WHERE seen_at IS NULL AND id IN ({marks})",
            (db.now_iso(), *ids),
        )
        for item in db.query(
            "SELECT i.*, d.system FROM digest_items i JOIN digests d ON d.id = i.digest_id "
            f"WHERE i.decision = ? AND i.id IN ({marks})",
            (Decision.SHOW, *ids),
        ):
            taste.put_mark(item["system"], item["id"], item["channel_title"], item_text(item), Mark.SEEN)
    return {"ok": True}


# ---------- filter systems ----------

def _item_system(item: dict) -> str:
    """The filter system that built the item's feed: marks teach it, not the one chosen now."""
    return db.query_one("SELECT system FROM digests WHERE id = ?", (item["digest_id"],))["system"]


def _mark(item: dict, mark: str) -> None:
    taste.put_mark(_item_system(item), item["id"], item["channel_title"], item_text(item), mark)


@app.put("/api/items/{item_id}/mark", summary="\"Not interesting\" / \"More like this\": teach the filter system")
async def items_mark(item_id: int, body: MarkIn):
    """A disliked news leaves the feed; taking the mark back returns it."""
    if body.mark is not None and body.mark not in Mark.BY_USER:
        raise HTTPException(400, t("taste.unknown_mark"))
    item = _get_item(item_id)
    system = _item_system(item)
    if system not in FilterSystem.LEARNING:
        raise HTTPException(400, t("taste.no_marks_in_rules"))
    if body.mark is None:
        taste.drop_mark(system, item_id, seen=item["seen_at"] is not None)
        _set_item_decision(item, Decision.SHOW, None, None, item["restored"])
    else:
        _mark(item, body.mark)
        if body.mark == Mark.DISLIKED:
            _set_item_decision(item, Decision.HIDE, None, t("taste.disliked"), item["restored"])
    return {"item_id": item_id, "mark": body.mark}


async def _filter_payload() -> dict:
    return {
        "system": taste.system(),
        "news_per_day": taste.news_per_day(),
        "news_per_day_range": [taste.NEWS_PER_DAY_MIN, taste.NEWS_PER_DAY_MAX],
        "stats": taste.stats(),
        "memo": taste.memo()["text"],
        "embedding": {"model": settings.embedding_model, "available": await llm.has_model(settings.embedding_model)},
        "rules": len(_active_rules()),
    }


@app.get("/api/filter", summary="Filter systems: the chosen one, how well each of them works, news a day")
async def filter_get():
    return await _filter_payload()


@app.put("/api/filter", summary="Choose the filter system (1.0–4.0) and how many news a day the learning ones show")
async def filter_put(body: FilterSystemIn):
    """Works from the next digest on; the current feed is rebuilt with POST /api/digests/{id}/refilter."""
    try:
        taste.save_settings(body.system, body.news_per_day)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return await _filter_payload()


@app.delete("/api/filter/{system}/marks", summary="Start the learning of a filter system over: delete its marks")
async def filter_forget(system: str):
    if system not in FilterSystem.LEARNING:
        raise HTTPException(400, t("taste.unknown_system"))
    taste.forget(system)
    return await _filter_payload()


# ---------- profile ----------

@app.get("/api/questionnaire", summary="\"About me\" questionnaire: questions in the UI language and saved answers")
async def questionnaire_get():
    return {"questions": user_info.questions(), "answers": user_info.answers()}


@app.put("/api/questionnaire", summary="Save the questionnaire answers: they are added to the info about the user")
async def questionnaire_put(body: QuestionnaireIn):
    """Replaces all answers; unknown questions and options are dropped, empty answers removed."""
    return {"answers": user_info.save_answers(body.answers)}


# ---------- LLM ----------

@app.get("/api/llm/status", summary="LM Studio availability and models")
async def llm_status():
    return await llm.status()


@app.put("/api/llm/model", summary="Choose LM Studio model (empty = auto)")
async def llm_model(body: ModelIn):
    db.set_setting(SettingKey.LLM_MODEL, (body.model or "").strip() or None)
    return await llm.status()


@app.put("/api/llm/fast_filter", summary="Fast filtering: compact prompt and shorter post text")
async def llm_fast_filter(body: FastFilterIn):
    db.set_setting(SettingKey.FAST_FILTER, FastFilter.ON if body.enabled else None)
    return await llm.status()


@app.get("/api/llm/scout", summary="New model candidates from the last check of Hugging Face")
async def llm_scout():
    return scout.view(model_scout.running)


@app.post("/api/llm/scout/check", summary="Check Hugging Face for new models that likely suit this Mac better")
async def llm_scout_check():
    if not model_scout.running:
        await scout_check()
    return scout.view(model_scout.running)


@app.put("/api/llm/scout/ram", summary="Set the computer's memory: the largest model size follows it, then check again")
async def llm_scout_ram(body: ScoutRamIn):
    scout.set_ram_gb(body.ram_gb)
    if not model_scout.running:
        await scout_check()
    return scout.view(model_scout.running)


@app.post("/api/llm/scout/dismiss", summary="Hide a model from the new model candidates")
async def llm_scout_dismiss(body: ScoutDismissIn):
    scout.dismiss(body.model_id.strip())
    return scout.view(model_scout.running)


# ---------- outages ----------

@app.get("/api/outages", summary="Power and water at the user's address from the last analysis")
async def outages_get():
    """The current state is worked out from the stored outage intervals at request time."""
    return outages.report_view()


@app.post("/api/outages/analyze", summary="Read the outage channels and analyze power and water at the user's address")
async def outages_analyze():
    return await outages.analyze(telegram, llm)


@app.get("/api/outages/settings", summary="Outage channels by utility and the power outage group")
async def outages_settings():
    return {
        "channels": db.query("SELECT * FROM outage_channels ORDER BY utility, title COLLATE NOCASE"),
        "group": db.get_setting(SettingKey.OUTAGE_GROUP) or "",
        "address": user_info.address(),
    }


@app.post("/api/outages/channels", summary="Add a power or water outage channel by @username, link or Telegram id")
async def outages_channels_add(body: OutageChannelIn):
    if body.utility not in Utility.ALL:
        raise HTTPException(400, t("outage.utility_unknown"))
    if not body.ref and not body.tg_id:
        raise HTTPException(400, t("api.channel_required"))
    info = await telegram.resolve(body.ref, body.tg_id)
    if db.query_one("SELECT id FROM outage_channels WHERE utility = ? AND tg_id = ?", (body.utility, info["tg_id"])):
        raise HTTPException(400, t("api.channel_exists", title=info["title"]))
    channel_id = db.execute(
        "INSERT INTO outage_channels(utility, tg_id, username, title, avatar, created_at) VALUES(?, ?, ?, ?, ?, ?)",
        (body.utility, info["tg_id"], info["username"], info["title"], info["avatar"], db.now_iso()),
    )
    return db.query_one("SELECT * FROM outage_channels WHERE id = ?", (channel_id,))


@app.delete("/api/outages/channels/{channel_id}", summary="Remove an outage channel")
async def outages_channels_delete(channel_id: int):
    db.execute("DELETE FROM outage_channels WHERE id = ?", (channel_id,))
    return {"ok": True}


@app.put("/api/outages/group", summary="Set the power outage group (empty = the AI works it out from the address)")
async def outages_group(body: OutageGroupIn):
    group = body.group.strip()
    db.set_setting(SettingKey.OUTAGE_GROUP, group or None)
    return {"group": group}


# ---------- talks (group chats) ----------

def _chats_payload(report_id: int | None = None) -> dict:
    report = chats.report(report_id)
    if report_id is not None and report is None:
        raise HTTPException(404, t("chats.not_found"))
    return {
        "report": report,
        "saved": chats.saved_reports(),
        "sources": db.query("SELECT id FROM chat_sources LIMIT 1") != [],
        "default_hours": settings.chat_default_hours,
        "max_hours": settings.chat_max_hours,
        **chats_runner.state(),
    }


@app.get("/api/chats", summary="Latest \"what people talk about\" report, saved reports and the state of a build")
async def chats_get():
    return _chats_payload()


@app.get("/api/chats/reports/{report_id}", summary="A saved \"what people talk about\" report")
async def chats_report(report_id: int):
    return _chats_payload(report_id)


@app.post("/api/chats/build", summary="Read the group chats and make a \"what people talk about\" report")
async def chats_build(body: ChatsBuildIn):
    """Runs in the background: the state and the result come from GET /api/chats."""
    await chats_runner.start(body.hours if body.hours and body.hours > 0 else None)
    return _chats_payload()


@app.get("/api/chats/sources", summary="Group chats the talks are read from")
async def chats_sources():
    return db.query("SELECT * FROM chat_sources ORDER BY title COLLATE NOCASE")


@app.get("/api/chats/dialogs", summary="Group chats the account is in, for picking")
async def chats_dialogs():
    added = {(row["peer_kind"], row["tg_id"]) for row in db.query("SELECT peer_kind, tg_id FROM chat_sources")}
    return [{**d, "added": (d["peer_kind"], d["tg_id"]) in added} for d in await telegram.group_dialogs()]


@app.post("/api/chats/sources", summary="Add a group chat by @username, link or Telegram id")
async def chats_sources_add(body: ChatSourceIn):
    if not body.ref and not body.tg_id:
        raise HTTPException(400, t("api.channel_required"))
    peer_kind = body.peer_kind if body.peer_kind in PeerKind.ALL else None
    info = await telegram.resolve_chat(body.ref, body.tg_id, peer_kind)
    if db.query_one("SELECT id FROM chat_sources WHERE peer_kind = ? AND tg_id = ?", (info["peer_kind"], info["tg_id"])):
        raise HTTPException(400, t("chats.exists", title=info["title"]))
    source_id = db.execute(
        "INSERT INTO chat_sources(peer_kind, tg_id, username, title, avatar, created_at) VALUES(?, ?, ?, ?, ?, ?)",
        (info["peer_kind"], info["tg_id"], info["username"], info["title"], info["avatar"], db.now_iso()),
    )
    return db.query_one("SELECT * FROM chat_sources WHERE id = ?", (source_id,))


@app.delete("/api/chats/sources/{source_id}", summary="Remove a group chat")
async def chats_sources_delete(source_id: int):
    db.execute("DELETE FROM chat_sources WHERE id = ?", (source_id,))
    return {"ok": True}


# ---------- watch ----------

def _watch_payload() -> dict:
    return {"items": watch.items(), "web_search": bool(settings.tavily_api_key), **watch_runner.state()}


@app.get("/api/watch", summary="Things being watched with their last answers and the state of a check")
async def watch_get():
    return _watch_payload()


@app.post("/api/watch", summary="Add something to watch")
async def watch_add(body: WatchIn):
    return watch.add(body.text)


@app.post("/api/watch/check", summary="Search the web for every watched thing that hasn't happened yet (or for one) and tell whether it has happened")
async def watch_check(body: WatchCheckIn):
    """Runs in the background: the state and the answers come from GET /api/watch.

    `started` is false when everything has already been checked today.
    """
    started = watch_runner.start(body.item_id)
    return {**_watch_payload(), "started": started}


@app.post("/api/watch/seen", summary="The user has seen that these things have happened: no longer counted on the tab")
async def watch_seen(body: SeenIn):
    watch.mark_seen(body.item_ids)
    return {"ok": True}


@app.delete("/api/watch/{item_id}", summary="Stop watching")
async def watch_delete(item_id: int):
    watch.delete(item_id)
    return {"ok": True}


# ---------- morning run (Mac agent) ----------

@app.get("/api/morning", summary="Morning run: settings, progress of the current or last run")
async def morning_get():
    return morning_runner.state()


@app.put("/api/morning/settings", summary="Turn the morning run on or off, set its time, steps and digest period")
async def morning_settings(body: MorningSettingsIn):
    try:
        morning.save_settings(body.enabled, body.time, body.steps, body.weekly_period)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return morning_runner.state()


@app.post(
    "/api/morning/run",
    summary="Start the morning run: the chosen steps one after another (the Mac agent calls it on unlock)",
)
async def morning_run(body: MorningRunIn):
    """`result`: started, running, disabled, done_today, too_early, no_steps or not_ready (Telegram / LM Studio not back yet)."""
    result, detail = await morning_runner.start(body.force)
    return {"result": result, "detail": detail, **morning_runner.state()}


# ---------- digest ----------

@app.post(
    "/api/digest/start",
    summary="Build digest: news since the previous successful digest up to now, or for the given past days",
)
async def digest_start(body: DigestStartIn):
    digest_id = await runner.start(body.first_since, body.date_from, body.date_to)
    return {"digest_id": digest_id}


@app.post("/api/digest/cancel", summary="Cancel the running digest")
async def digest_cancel():
    await runner.cancel()
    return {"ok": True}


@app.get("/api/digest/progress", summary="Server-sent events stream with digest progress")
async def digest_progress(request: Request):
    async def stream():
        while True:
            if await request.is_disconnected():
                break
            snapshot = runner.state.snapshot()
            yield f"data: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
            if not snapshot["running"]:
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/digests/{digest_id}/refilter", summary="Check news shown in the feed against the current rules again")
async def digests_refilter(digest_id: int, body: RefilterIn):
    """Runs in the background like a digest: progress comes from /api/digest/progress."""
    await runner.refilter(digest_id, body.item_ids)
    return {"digest_id": digest_id}


# The "Most important" block needs at least this many news in the feed to pick from.
HIGHLIGHTS_MIN_NEWS = 3
# One pick at a time: a reload while the LLM works waits for it and gets the cached answer.
_highlights_lock = asyncio.Lock()
# Links that invite to a private Telegram channel or chat: a post with this many is cross-promotion, not news.
INVITE_LINK_RE = re.compile(r"t\.me/(?:\+|joinchat/)[\w-]+", re.I)
HIGHLIGHTS_MAX_INVITE_LINKS = 2


def _is_promo(text_html: str | None) -> bool:
    return len(set(INVITE_LINK_RE.findall(text_html or ""))) >= HIGHLIGHTS_MAX_INVITE_LINKS


def _cached_highlights(digest: dict, ids: list[int]) -> list[dict] | None:
    """The cached pick when it was made from these news or from more of them (some were hidden or read since).

    None when the feed has news the pick never saw, or when all picked news are gone from the feed.
    """
    if not digest["highlights"]:
        return None
    cache = json.loads(digest["highlights"])
    wanted, known = set(ids), set(cache["item_ids"])
    if cache["lang"] != get_lang() or cache.get("prompt") != highlights_prompt_version() \
            or not wanted <= known:
        return None
    items = [entry for entry in cache["items"] if entry["id"] in wanted]
    return items if items or wanted == known else None


@app.post("/api/digests/{digest_id}/highlights", summary="Most important of the news shown in the feed (LLM pick, cached)")
async def digests_highlights(digest_id: int, body: HighlightsIn):
    ids = list(dict.fromkeys(body.item_ids))
    if len(ids) < HIGHLIGHTS_MIN_NEWS:
        return {"items": []}
    async with _highlights_lock:
        digest = db.query_one("SELECT * FROM digests WHERE id = ?", (digest_id,))
        if digest is None:
            raise HTTPException(404, t("api.digest_not_found"))
        cached = _cached_highlights(digest, ids)
        if cached is not None:
            return {"items": cached}
        marks = ",".join("?" * len(ids))
        rows = db.query(
            "SELECT id, channel_title, text_html, merged_text FROM digest_items "
            f"WHERE digest_id = ? AND decision = ? AND id IN ({marks}) ORDER BY posted_at, id",
            (digest_id, Decision.SHOW, *ids),
        )
        news = [
            {"id": row["id"], "channel": row["channel_title"], "text": text}
            for row in rows if (text := item_text(row)) and not _is_promo(row["text_html"])
        ]
        picked = []
        if len(news) >= HIGHLIGHTS_MIN_NEWS:
            picked = await llm.highlights(news, user_info.user_profile(), settings.highlights_max)
        cache = {
            "lang": get_lang(), "prompt": highlights_prompt_version(), "item_ids": ids, "items": picked,
        }
        db.execute(
            "UPDATE digests SET highlights = ? WHERE id = ?",
            (json.dumps(cache, ensure_ascii=False), digest_id),
        )
    return {"items": picked}


@app.get("/api/digests", summary="Digest history")
async def digests_list():
    return db.query("SELECT * FROM digests WHERE status <> ? ORDER BY id DESC", (DigestStatus.RUNNING,))


@app.post("/api/digests/reset", summary="Delete all collected news and reset channel watermarks")
async def digests_reset():
    """Next digest starts from scratch: channels, rules and Telegram session are kept."""
    if runner.running:
        raise HTTPException(400, t("api.digest_busy"))
    db.execute("DELETE FROM digests")  # digest_items go by ON DELETE CASCADE
    db.execute("UPDATE channels SET fetched_until = NULL")
    shutil.rmtree(settings.media_dir / "digests", ignore_errors=True)
    return {"ok": True}


# ---------- digest of a period ----------

class WeeklyIn(BaseModel):
    date_from: date
    date_to: date


def _weekly_payload(date_from: date | None, date_to: date | None) -> dict:
    if not date_from or not date_to:
        date_from, date_to = weekly.week_bounds()
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return {
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
        "report": weekly.latest_report(date_from, date_to), "saved": weekly.saved_periods(),
        **weekly_runner.state(),
    }


@app.get("/api/weekly", summary="Digest of a period (last saved), saved periods and the state of a build")
async def weekly_get(date_from: date | None = None, date_to: date | None = None):
    """Without dates: the current week (Monday to today)."""
    return _weekly_payload(date_from, date_to)


@app.post("/api/weekly", summary="Build the digest of a period: the main shifts and their impact on IT")
async def weekly_build(body: WeeklyIn):
    """Runs in the background: the state and the result come from GET /api/weekly.

    Days with no news in the archive are read from the channels first and archived for good.
    """
    await weekly_runner.start(body.date_from, body.date_to)
    return _weekly_payload(body.date_from, body.date_to)


@app.get("/api/weekly/news", summary="The archived news behind a fact of a digest of a period")
def weekly_news(
    ids: list[int] | None = Query(None),
    fact: str = "", period_from: int = 0, period_to: int = 0, context: str = "",
):
    """The news cited by the AI (`ids`, digests built since facts carry them); without them, the best matches
    of the fact's words among the period's unique news (`context`, the shift's title, breaks ties)."""
    if ids:
        return {"news": weekly.news_by_ids(ids[:weekly.FACT_NEWS_LIMIT])}
    return {"news": weekly.fact_news(fact, period_from, period_to, context) if fact else []}


@app.get("/api/archive/days", summary="Unique news per day of the archive, for the digest calendar")
async def archive_days():
    return {"days": archive.news_days(), "today": datetime.now(settings.timezone).date().isoformat()}


# ---------- news archive (read-only: news can't be deleted) ----------

@app.get("/api/archive/stats", summary="News archive size: totals, period, per channel")
async def archive_stats():
    return archive.stats()


@app.get("/api/archive/news", summary="Archived news, newest first, with optional period, channel and text filters")
async def archive_news(
    since: datetime | None = None,
    until: datetime | None = None,
    source_id: int | None = None,
    q: str | None = None,
    unique: bool = False,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    return archive.news(since, until, source_id, q, unique, limit, offset)


def _latest_digest() -> dict | None:
    return db.query_one("SELECT * FROM digests WHERE status <> ? ORDER BY id DESC LIMIT 1", (DigestStatus.RUNNING,))


def unseen_news() -> int:
    """News of the feed the user hasn't seen yet."""
    digest = _latest_digest()
    if digest is None:
        return 0
    return db.query_one(
        "SELECT COUNT(*) AS n FROM digest_items WHERE digest_id = ? AND decision <> ? AND seen_at IS NULL",
        (digest["id"], Decision.HIDE),
    )["n"]


def _digest_payload(digest: dict | None):
    if digest is None:
        return {"digest": None, "items": []}
    items = db.query(
        "SELECT i.*, f.rule AS rule_text, f.active AS rule_active, f.false_hides AS rule_false_hides, m.mark "
        "FROM digest_items i LEFT JOIN filters f ON f.id = i.rule_id "
        "LEFT JOIN taste_marks m ON m.item_id = i.id AND m.system = ? "
        "WHERE i.digest_id = ? ORDER BY i.posted_at, i.id",
        (digest["system"], digest["id"]),
    )
    for item in items:
        item["media"] = json.loads(item["media"] or "[]")
        item["also_in"] = json.loads(item["also_in"] or "[]")
        item["sources"] = json.loads(item["sources"] or "[]")
        item["hidden"] = item["decision"] == Decision.HIDE
        item["seen"] = item["seen_at"] is not None
        item["rule_needs_review"] = (item["rule_false_hides"] or 0) >= settings.rule_false_hides_warn
    return {"digest": digest, "items": items}


@app.get("/api/digests/latest", summary="Latest finished digest with items")
async def digests_latest():
    return _digest_payload(_latest_digest())


@app.get("/api/digests/{digest_id}", summary="Digest with items")
async def digests_get(digest_id: int):
    digest = db.query_one("SELECT * FROM digests WHERE id = ?", (digest_id,))
    if digest is None:
        raise HTTPException(404, t("api.digest_not_found"))
    return _digest_payload(digest)


# ---------- static ----------

settings.media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.media_dir), name="media")


class RevalidatedStaticFiles(StaticFiles):
    """UI assets change on every rebuild: make the browser revalidate them (ETag) instead of using a stale copy."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index():
    # The page must match the UI assets of the running build: revalidate it as well.
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "favicon-32.png", media_type="image/png")
