"""Telegram user client (Telethon): login, channel resolving, posts and media fetching."""
import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl.types import Channel, Chat, Message, MessageMediaWebPage, PeerChannel, PeerChat, WebPage

from .i18n import t

from .config import settings
from .db import PeerKind

log = logging.getLogger("morning-news.telegram")

LINK_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(.+)$", re.I)
PRIVATE_LINK_RE = re.compile(r"^c/(\d+)")
USERNAME_RE = re.compile(r"^(?:s/)?([A-Za-z0-9_]{4,})")
# Link to one channel message: t.me/<username>/<id> or t.me/c/<tg_id>/<id>.
MESSAGE_LINK_RE = re.compile(r"^(?:https?://)?t\.me/(?:c/(\d+)|([A-Za-z0-9_]{4,}))/(\d+)(?:\?.*)?$", re.I)
# Videos are streamed from Telegram in parts of this size (the largest Telegram serves per request).
VIDEO_PART = 512 * 1024
# Messages of videos being watched are kept, so each seek does not ask Telegram for the message again.
VIDEO_CACHE_SIZE = 32
VIDEO_CACHE_TTL = 30 * 60


class TelegramError(Exception):
    pass


@dataclass
class Post:
    channel: dict[str, Any]
    messages: list[Message]
    posted_at: datetime
    message_id: int
    text_plain: str
    text_html: str
    link: str = field(default="")
    # Original message id ("<channel id>/<message id>"): the source post for forwards, else this post.
    origin: str = field(default="")
    # Archive metadata of the text message (the first one for a media-only album).
    views: int | None = None
    forwards: int | None = None
    edited_at: datetime | None = None


@dataclass
class ChatMessage:
    """A message of a group chat, as the Talks page needs it."""
    id: int
    posted_at: datetime
    sender_id: int | None
    text: str
    reply_to: int | None = None   # id of the message this one answers
    topic: int | None = None      # forum topic (thread) id
    reactions: int = 0
    bot: bool = False


def chat_link(chat: dict[str, Any], message_id: int) -> str:
    """Link to a chat message; old basic groups have none."""
    if chat.get("peer_kind") == PeerKind.CHAT:
        return ""
    return post_link(chat, message_id)


def _mask_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 6:
        return phone
    return f"+{digits[:3]}•••••{digits[-2:]}"


def post_origin(channel: dict[str, Any], message: Message) -> str:
    fwd = message.fwd_from
    if fwd is not None and isinstance(fwd.from_id, PeerChannel) and fwd.channel_post:
        return f"{fwd.from_id.channel_id}/{fwd.channel_post}"
    return f"{channel['tg_id']}/{message.id}"


def post_link(channel: dict[str, Any], message_id: int) -> str:
    if channel.get("username"):
        return f"https://t.me/{channel['username']}/{message_id}"
    return f"https://t.me/c/{channel['tg_id']}/{message_id}"


class TelegramService:
    def __init__(self) -> None:
        self._client: TelegramClient | None = None
        self._lock = asyncio.Lock()
        self._phone: str | None = None
        self._code_hash: str | None = None
        self._password_needed = False
        self._download_slots = asyncio.Semaphore(settings.tg_concurrency)
        self._videos: OrderedDict[tuple[int, int], tuple[float, Message]] = OrderedDict()

    @property
    def configured(self) -> bool:
        return bool(settings.tg_api_id and settings.tg_api_hash)

    async def client(self) -> TelegramClient:
        if not self.configured:
            raise TelegramError(t("tg.no_keys"))
        async with self._lock:
            if self._client is None:
                settings.data_dir.mkdir(parents=True, exist_ok=True)
                self._client = TelegramClient(
                    str(settings.data_dir / "telegram"),
                    settings.tg_api_id,
                    settings.tg_api_hash,
                    device_model="Morning News",
                    system_version="Docker",
                    app_version="1.0",
                )
                self._client.parse_mode = "html"
            if not self._client.is_connected():
                await self._client.connect()
        return self._client

    async def authorized_client(self) -> TelegramClient:
        client = await self.client()
        if not await client.is_user_authorized():
            raise TelegramError(t("tg.not_connected"))
        return client

    async def disconnect(self) -> None:
        if self._client is not None and self._client.is_connected():
            await self._client.disconnect()

    # ---------- auth ----------

    async def status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "configured": self.configured,
            "authorized": False,
            "user": None,
            "phone_in_env": bool(settings.tg_phone),
            "phone_hint": _mask_phone(settings.tg_phone) if settings.tg_phone else None,
            "code_sent": self._code_hash is not None,
            "password_needed": self._password_needed,
            "error": None,
        }
        if not self.configured:
            return result
        try:
            client = await self.client()
            if await client.is_user_authorized():
                me = await client.get_me()
                result["authorized"] = True
                result["user"] = {
                    "name": " ".join(filter(None, [me.first_name, me.last_name])),
                    "username": me.username,
                    "phone": _mask_phone(me.phone or ""),
                }
        except Exception as e:  # network problems etc.
            result["error"] = str(e)
        return result

    async def send_code(self, phone: str | None) -> None:
        phone = (phone or settings.tg_phone).strip()
        if not phone:
            raise TelegramError(t("tg.phone_required"))
        client = await self.client()
        try:
            sent = await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            raise TelegramError(t("tg.bad_phone"))
        except FloodWaitError as e:
            raise TelegramError(t("tg.flood", seconds=e.seconds))
        self._phone = phone
        self._code_hash = sent.phone_code_hash
        self._password_needed = False

    async def sign_in(self, code: str) -> dict[str, bool]:
        if not self._code_hash:
            raise TelegramError(t("tg.code_first"))
        client = await self.client()
        try:
            await client.sign_in(phone=self._phone, code=code.strip(), phone_code_hash=self._code_hash)
        except PhoneCodeInvalidError:
            raise TelegramError(t("tg.bad_code"))
        except PhoneCodeExpiredError:
            self._code_hash = None
            raise TelegramError(t("tg.code_expired"))
        except SessionPasswordNeededError:
            if settings.tg_password:
                await self.sign_in_password(settings.tg_password)
                return {"password_needed": False}
            self._password_needed = True
            return {"password_needed": True}
        self._reset_login()
        return {"password_needed": False}

    async def sign_in_password(self, password: str) -> None:
        client = await self.client()
        try:
            await client.sign_in(password=password)
        except PasswordHashInvalidError:
            raise TelegramError(t("tg.bad_password"))
        self._reset_login()

    async def logout(self) -> None:
        client = await self.client()
        await client.log_out()
        self._client = None
        self._reset_login()

    def _reset_login(self) -> None:
        self._phone = None
        self._code_hash = None
        self._password_needed = False

    # ---------- channels ----------

    async def dialogs(self) -> list[dict[str, Any]]:
        client = await self.authorized_client()
        result = []
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            if isinstance(entity, Channel):
                result.append({
                    "tg_id": entity.id,
                    "title": entity.title,
                    "username": entity.username,
                    "broadcast": bool(entity.broadcast),
                })
        return result

    async def resolve(self, ref: str | None = None, tg_id: int | None = None) -> dict[str, Any]:
        client = await self.authorized_client()
        try:
            if tg_id:
                entity = await client.get_entity(PeerChannel(int(tg_id)))
            else:
                entity = await client.get_entity(self._normalize_ref(ref or ""))
        except (ValueError, TypeError) as e:
            raise TelegramError(t("tg.channel_not_found", error=e))
        if not isinstance(entity, Channel):
            raise TelegramError(t("tg.not_channel"))
        return {
            "tg_id": entity.id,
            "title": entity.title,
            "username": entity.username,
            "avatar": await self._download_avatar(client, entity),
        }

    @staticmethod
    def _normalize_ref(ref: str) -> Any:
        ref = ref.strip()
        if not ref:
            raise TelegramError(t("tg.ref_required"))
        match = LINK_RE.match(ref)
        if match:
            path = match.group(1)
            if path.startswith("+") or path.startswith("joinchat/"):
                return ref  # invite link, works only if already joined
            private = PRIVATE_LINK_RE.match(path)
            if private:
                return PeerChannel(int(private.group(1)))
            username = USERNAME_RE.match(path)
            if username:
                return username.group(1)
        return ref.lstrip("@")

    @staticmethod
    async def _download_avatar(client: TelegramClient, entity: Channel) -> str | None:
        target = settings.media_dir / "avatars" / f"{entity.id}.jpg"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            saved = await client.download_profile_photo(entity, file=str(target), download_big=False)
        except Exception as e:
            log.warning("avatar download failed for %s: %s", entity.id, e)
            return None
        return f"/media/avatars/{entity.id}.jpg" if saved else None

    async def _input_entity(self, client: TelegramClient, channel: dict[str, Any]):
        try:
            return await client.get_input_entity(PeerChannel(channel["tg_id"]))
        except (ValueError, TypeError):
            if channel.get("username"):
                return await client.get_input_entity(channel["username"])
            await client.get_dialogs()  # refresh entity cache
            return await client.get_input_entity(PeerChannel(channel["tg_id"]))

    # ---------- posts ----------

    async def fetch_posts(self, channel: dict[str, Any], since: datetime, until: datetime) -> list[Post]:
        client = await self.authorized_client()
        timeout_error = TelegramError(t("tg.timeout", title=channel.get("title") or channel["tg_id"]))
        try:
            entity = await asyncio.wait_for(self._input_entity(client, channel), settings.tg_timeout)
        except TimeoutError:
            raise timeout_error from None

        groups: dict[str, list[Message]] = {}
        messages = client.iter_messages(entity, limit=settings.max_posts_per_channel or None)
        while True:
            # Each batch of messages is one request: it gets its own time limit, the whole reading doesn't.
            try:
                msg = await asyncio.wait_for(anext(messages), settings.tg_timeout)
            except StopAsyncIteration:
                break
            except TimeoutError:
                log.warning("Telegram request timed out: channel %s", channel["tg_id"])
                raise timeout_error from None
            if msg.date < since:
                break
            if msg.date > until or msg.action is not None:
                continue
            key = f"g{msg.grouped_id}" if msg.grouped_id else f"m{msg.id}"
            groups.setdefault(key, []).append(msg)

        posts = []
        for messages in groups.values():
            messages.sort(key=lambda m: m.id)
            with_text = next((m for m in messages if m.raw_text), None)
            if with_text is None and not any(m.media for m in messages):
                continue
            first = messages[0]
            main = with_text or first
            posts.append(Post(
                channel=channel,
                messages=messages,
                posted_at=first.date,
                message_id=first.id,
                text_plain=with_text.raw_text if with_text else "",
                text_html=with_text.text if with_text else "",
                link=post_link(channel, first.id),
                origin=post_origin(channel, main),
                views=main.views,
                forwards=main.forwards,
                edited_at=main.edit_date,
            ))
        return posts

    # ---------- group chats (Talks page) ----------

    async def group_dialogs(self) -> list[dict[str, Any]]:
        """Group chats of the account: supergroups and old basic groups, no broadcast channels."""
        client = await self.authorized_client()
        result = []
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            if isinstance(entity, Channel) and not entity.broadcast:
                kind = PeerKind.CHANNEL
            elif isinstance(entity, Chat) and not getattr(entity, "deactivated", False):
                kind = PeerKind.CHAT
            else:
                continue
            result.append({
                "peer_kind": kind,
                "tg_id": entity.id,
                "title": entity.title,
                "username": getattr(entity, "username", None),
            })
        return result

    async def resolve_chat(self, ref: str | None = None, tg_id: int | None = None,
                           peer_kind: str | None = None) -> dict[str, Any]:
        client = await self.authorized_client()
        try:
            if tg_id:
                peer = PeerChat(int(tg_id)) if peer_kind == PeerKind.CHAT else PeerChannel(int(tg_id))
                entity = await client.get_entity(peer)
            else:
                entity = await client.get_entity(self._normalize_ref(ref or ""))
        except (ValueError, TypeError) as e:
            raise TelegramError(t("tg.channel_not_found", error=e))
        if isinstance(entity, Channel) and not entity.broadcast:
            kind = PeerKind.CHANNEL
        elif isinstance(entity, Chat):
            kind = PeerKind.CHAT
        else:
            raise TelegramError(t("tg.not_group"))
        return {
            "peer_kind": kind,
            "tg_id": entity.id,
            "title": entity.title,
            "username": getattr(entity, "username", None),
            "avatar": await self._download_avatar(client, entity),
        }

    async def fetch_chat_messages(self, chat: dict[str, Any], since: datetime, until: datetime,
                                  limit: int) -> list[ChatMessage]:
        """Text messages of a group chat in the period, oldest first; at most `limit` newest ones."""
        client = await self.authorized_client()
        timeout_error = TelegramError(t("tg.timeout", title=chat.get("title") or chat["tg_id"]))
        try:
            if chat.get("peer_kind") == PeerKind.CHAT:
                entity = await asyncio.wait_for(client.get_input_entity(PeerChat(chat["tg_id"])), settings.tg_timeout)
            else:
                entity = await asyncio.wait_for(self._input_entity(client, chat), settings.tg_timeout)
        except TimeoutError:
            raise timeout_error from None
        except (ValueError, TypeError) as e:
            raise TelegramError(t("tg.channel_not_found", error=e)) from e

        result: list[ChatMessage] = []
        messages = client.iter_messages(entity, limit=limit)
        while True:
            try:
                msg = await asyncio.wait_for(anext(messages), settings.tg_timeout)
            except StopAsyncIteration:
                break
            except TimeoutError:
                log.warning("Telegram request timed out: chat %s", chat["tg_id"])
                raise timeout_error from None
            if msg.date < since:
                break
            if msg.date > until or msg.action is not None or not (msg.raw_text or "").strip():
                continue
            header = msg.reply_to
            reply_to = topic = None
            if header is not None:
                reply_to = getattr(header, "reply_to_msg_id", None)
                if getattr(header, "forum_topic", False):
                    topic = getattr(header, "reply_to_top_id", None) or reply_to
                    if reply_to == topic:
                        reply_to = None  # a plain message of the topic, not an answer
            reactions = getattr(msg, "reactions", None)
            result.append(ChatMessage(
                id=msg.id,
                posted_at=msg.date,
                sender_id=msg.sender_id,
                text=msg.raw_text,
                reply_to=reply_to,
                topic=topic,
                reactions=sum(r.count for r in reactions.results) if reactions and reactions.results else 0,
                bot=bool(getattr(msg.sender, "bot", False) or msg.via_bot_id),
            ))
        result.reverse()
        return result

    async def download_media(self, post: Post, target_dir: Path, url_prefix: str) -> list[dict[str, str]]:
        client = await self.authorized_client()
        target_dir.mkdir(parents=True, exist_ok=True)

        async def one(msg: Message) -> dict[str, str] | None:
            async with self._download_slots:
                try:
                    # A file in another DC can wait for an answer forever and hold the whole digest.
                    saved, kind = await asyncio.wait_for(
                        self._download_one(client, msg, target_dir), settings.tg_timeout,
                    )
                except Exception as e:
                    log.warning("media download failed for %s/%s: %r", post.channel["title"], msg.id, e)
                    return None
            if not saved:
                return None
            item = {"url": f"{url_prefix}/{Path(saved).name}", "kind": kind}
            if kind == "video":
                # Only the thumbnail is kept: the video itself plays in Telegram.
                item["link"] = post_link(post.channel, msg.id)
            return item

        downloaded = await asyncio.gather(*(one(msg) for msg in post.messages))
        return [item for item in downloaded if item]

    @staticmethod
    async def _download_one(client: TelegramClient, msg: Message, target_dir: Path) -> tuple[str | None, str]:
        if msg.photo:
            return await client.download_media(msg, file=str(target_dir / f"{msg.id}.jpg")), "photo"
        if msg.document and getattr(msg.document, "thumbs", None):
            kind = "video" if (msg.video or msg.gif) else "document"
            saved = await client.download_media(msg, file=str(target_dir / f"{msg.id}_thumb.jpg"), thumb=-1)
            return saved, kind
        media = msg.media
        if isinstance(media, MessageMediaWebPage) and isinstance(media.webpage, WebPage) and media.webpage.photo:
            saved = await client.download_media(media.webpage.photo, file=str(target_dir / f"{msg.id}_preview.jpg"))
            return saved, "preview"
        return None, ""

    # ---------- video streaming ----------

    async def video_message(self, channel: dict[str, Any], message_id: int) -> Message:
        """The message of a video, for streaming it without saving."""
        key = (channel["tg_id"], message_id)
        cached = self._videos.get(key)
        if cached and time.monotonic() - cached[0] < VIDEO_CACHE_TTL:
            self._videos.move_to_end(key)
            return cached[1]
        client = await self.authorized_client()
        entity = await asyncio.wait_for(self._input_entity(client, channel), settings.tg_timeout)
        msg = await asyncio.wait_for(client.get_messages(entity, ids=message_id), settings.tg_timeout)
        if not isinstance(msg, Message) or not msg.document or not (msg.video or msg.gif):
            raise TelegramError(t("tg.no_video"))
        self._videos[key] = (time.monotonic(), msg)
        while len(self._videos) > VIDEO_CACHE_SIZE:
            self._videos.popitem(last=False)
        return msg

    async def stream_video(self, msg: Message, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes start..end (inclusive) of the video, read from Telegram part by part."""
        client = await self.authorized_client()
        aligned = start - start % VIDEO_PART
        skip = start - aligned
        left = end - start + 1
        async for part in client.iter_download(
            msg.document, offset=aligned, request_size=VIDEO_PART, file_size=msg.document.size,
        ):
            data = bytes(part)[skip:left + skip]
            skip = 0
            if data:
                yield data
                left -= len(data)
            if left <= 0:
                break
