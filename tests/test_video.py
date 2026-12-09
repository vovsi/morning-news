"""Video streaming: any byte range is cut out of Telegram's aligned parts."""
import asyncio
from types import SimpleNamespace

from app.telegram import MESSAGE_LINK_RE, VIDEO_PART, TelegramService

VIDEO = bytes(i % 251 for i in range(VIDEO_PART * 3 + 1234))


class FakeClient:
    """Serves parts the way Telegram does: from an offset aligned to the part size."""

    async def iter_download(self, document, *, offset, request_size, file_size):
        assert offset % request_size == 0
        for start in range(offset, file_size, request_size):
            yield memoryview(VIDEO[start:start + request_size])


def _read(start: int, end: int) -> bytes:
    service = TelegramService()

    async def authorized_client():
        return FakeClient()

    service.authorized_client = authorized_client
    msg = SimpleNamespace(document=SimpleNamespace(size=len(VIDEO)))

    async def collect():
        return b"".join([part async for part in service.stream_video(msg, start, end)])

    return asyncio.run(collect())


def test_whole_file():
    assert _read(0, len(VIDEO) - 1) == VIDEO


def test_range_inside_one_part():
    assert _read(10, 20) == VIDEO[10:21]


def test_range_across_parts():
    start, end = VIDEO_PART - 7, VIDEO_PART * 2 + 99
    assert _read(start, end) == VIDEO[start:end + 1]


def test_tail_of_file():
    start = VIDEO_PART * 3 + 5
    assert _read(start, len(VIDEO) - 1) == VIDEO[start:]


def test_message_links():
    assert MESSAGE_LINK_RE.match("https://t.me/data_secrets/10506").groups() == (None, "data_secrets", "10506")
    assert MESSAGE_LINK_RE.match("https://t.me/c/1393960662/104232").groups() == ("1393960662", None, "104232")
    assert MESSAGE_LINK_RE.match("https://evil.example/t.me/x/1") is None
