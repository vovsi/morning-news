"""Morning News — FastAPI application: REST API, progress stream (SSE) and static UI."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db
from .config import settings
from .db import ChannelState, Decision, DigestStatus, SettingKey
from .digest import DigestError, DigestRunner
from .llm import LLMError, LLMService
from .telegram import TelegramError, TelegramService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

telegram = TelegramService()
llm = LLMService()
runner = DigestRunner(telegram, llm)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect()
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    yield
    await runner.cancel()
    await telegram.disconnect()
    await llm.close()
    db.close()


app = FastAPI(title="Morning News", version="1.0", lifespan=lifespan)


@app.exception_handler(TelegramError)
@app.exception_handler(LLMError)
@app.exception_handler(DigestError)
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


class ModelIn(BaseModel):
    model: str | None = None


class DigestStartIn(BaseModel):
    # Used only for channels never fetched before (first run / newly added).
    first_since: datetime | None = None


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


@app.post("/api/channels", summary="Add a channel by @username, link or Telegram id")
async def channels_add(body: ChannelIn):
    if not body.ref and not body.tg_id:
        raise HTTPException(400, "Укажите канал")
    info = await telegram.resolve(body.ref, body.tg_id)
    if db.query_one("SELECT id FROM channels WHERE tg_id = ?", (info["tg_id"],)):
        raise HTTPException(400, f"Канал «{info['title']}» уже добавлен")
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

@app.get("/api/filters", summary="News filter rules")
async def filters_list():
    return db.query("SELECT * FROM filters ORDER BY id")


@app.post("/api/filters", summary="Turn a free-text preference into a filter rule via LLM")
async def filters_add(body: FilterIn):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Опишите, что вы не хотите видеть")
    rule = await llm.summarize_preference(text)
    filter_id = db.execute(
        "INSERT INTO filters(source_text, rule, created_at) VALUES(?, ?, ?)",
        (text, rule, db.now_iso()),
    )
    return db.query_one("SELECT * FROM filters WHERE id = ?", (filter_id,))


@app.put("/api/filters/{filter_id}", summary="Edit a filter rule manually")
async def filters_update(filter_id: int, body: FilterPatch):
    rule = body.rule.strip()
    if not rule:
        raise HTTPException(400, "Правило не может быть пустым")
    db.execute("UPDATE filters SET rule = ? WHERE id = ?", (rule, filter_id))
    return db.query_one("SELECT * FROM filters WHERE id = ?", (filter_id,))


@app.delete("/api/filters/{filter_id}", summary="Delete a filter rule")
async def filters_delete(filter_id: int):
    db.execute("DELETE FROM filters WHERE id = ?", (filter_id,))
    return {"ok": True}


# ---------- LLM ----------

@app.get("/api/llm/status", summary="LM Studio availability and models")
async def llm_status():
    return await llm.status()


@app.put("/api/llm/model", summary="Choose LM Studio model (empty = auto)")
async def llm_model(body: ModelIn):
    db.set_setting(SettingKey.LLM_MODEL, (body.model or "").strip() or None)
    return await llm.status()


# ---------- digest ----------

@app.post("/api/digest/start", summary="Build digest: news since the previous successful digest up to now")
async def digest_start(body: DigestStartIn):
    digest_id = await runner.start(body.first_since)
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


@app.get("/api/digests", summary="Digest history")
async def digests_list():
    return db.query("SELECT * FROM digests WHERE status <> ? ORDER BY id DESC", (DigestStatus.RUNNING,))


def _digest_payload(digest: dict | None):
    if digest is None:
        return {"digest": None, "items": []}
    items = db.query(
        "SELECT * FROM digest_items WHERE digest_id = ? ORDER BY posted_at, id",
        (digest["id"],),
    )
    for item in items:
        item["media"] = json.loads(item["media"] or "[]")
        item["hidden"] = item["decision"] == Decision.HIDE
    return {"digest": digest, "items": items}


@app.get("/api/digests/latest", summary="Latest finished digest with items")
async def digests_latest():
    return _digest_payload(db.query_one(
        "SELECT * FROM digests WHERE status <> ? ORDER BY id DESC LIMIT 1",
        (DigestStatus.RUNNING,),
    ))


@app.get("/api/digests/{digest_id}", summary="Digest with items")
async def digests_get(digest_id: int):
    digest = db.query_one("SELECT * FROM digests WHERE id = ?", (digest_id,))
    if digest is None:
        raise HTTPException(404, "Сводка не найдена")
    return _digest_payload(digest)


# ---------- static ----------

settings.media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.media_dir), name="media")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")
