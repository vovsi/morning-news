"""Watch page: things the user waits for ("season 3 of …", "can I buy …") checked with a Google search.

For every item the AI makes search queries, Google is searched and the AI answers from the results
whether it has happened yet. Only the queries leave the computer.
"""
import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from . import db
from .config import settings
from .i18n import t
from .llm import LLMContextOverflow, LLMError, LLMService

log = logging.getLogger("morning-news.watch")

NEWS_URL = "https://news.google.com/rss/search"
SERPER_URL = "https://google.serper.dev/search"
SEARCH_TIMEOUT = 20
MAX_TEXT_CHARS = 300
# The answer is not asked for with fewer results than this when they don't fit into the model context.
MIN_RESULTS = 3
# Google's interface language and country of a query's language.
LOCALES = {"en": ("en-US", "US"), "ru": ("ru", "UA"), "uk": ("uk", "UA")}
WORD_RE = re.compile(r"\w+")


class WatchError(Exception):
    pass


def parse_news(xml: str) -> list[dict]:
    """Google News RSS → [{"title", "link", "source", "date", "snippet"}]."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise WatchError(t("watch.search_failed", error=e)) from e
    result = []
    for item in root.iter("item"):
        source = (item.findtext("source") or "").strip()
        try:
            date = parsedate_to_datetime(item.findtext("pubDate") or "").date().isoformat()
        except (ValueError, TypeError):
            date = ""
        result.append({
            "title": (item.findtext("title") or "").strip().removesuffix(f" - {source}"),
            "link": (item.findtext("link") or "").strip(),
            "source": source, "date": date, "snippet": "",
        })
    return result


def parse_serper(data: dict) -> list[dict]:
    """Google web results from Serper, in the same form as parse_news."""
    return [
        {
            "title": str(x.get("title") or "").strip(),
            "link": str(x.get("link") or "").strip(),
            "source": httpx.URL(x["link"]).host.removeprefix("www.") if x.get("link") else "",
            "date": str(x.get("date") or ""),
            "snippet": str(x.get("snippet") or "").strip(),
        }
        for x in data.get("organic") or []
    ]


def merge_results(lists: list[list[dict]], limit: int) -> list[dict]:
    """Best results of every query in turn, without repeats and links that are not web pages."""
    result, seen = [], set()
    for rank in range(max(map(len, lists), default=0)):
        for found in lists:
            if rank >= len(found):
                continue
            entry = found[rank]
            key = " ".join(WORD_RE.findall(entry["title"].lower()))
            if not key or key in seen or not entry["link"].startswith(("https://", "http://")):
                continue
            seen.add(key)
            result.append(entry)
    return result[:limit]


async def search(http: httpx.AsyncClient, query: str, lang: str) -> list[dict]:
    hl, gl = LOCALES[lang]
    try:
        if settings.serper_api_key:
            r = await http.post(SERPER_URL, json={"q": query, "hl": lang, "gl": gl.lower()},
                                headers={"X-API-KEY": settings.serper_api_key})
            r.raise_for_status()
            return parse_serper(r.json())
        r = await http.get(NEWS_URL, params={"q": query, "hl": hl, "gl": gl, "ceid": f"{gl}:{lang}"})
        r.raise_for_status()
        return parse_news(r.text)
    except httpx.HTTPStatusError as e:
        raise WatchError(t("watch.search_failed", error=f"HTTP {e.response.status_code}")) from e
    except (httpx.HTTPError, ValueError) as e:
        raise WatchError(t("watch.search_failed", error=repr(e))) from e


def _view(row: dict) -> dict:
    return {**row, "result": json.loads(row["result"]) if row["result"] else None}


def items() -> list[dict]:
    return [_view(row) for row in db.query("SELECT * FROM watch_items ORDER BY id DESC")]


def add(text: str) -> dict:
    text = " ".join(text.split())
    if not text:
        raise WatchError(t("watch.text_required"))
    if len(text) > MAX_TEXT_CHARS:
        raise WatchError(t("watch.text_too_long", n=MAX_TEXT_CHARS))
    if db.query_one("SELECT id FROM watch_items WHERE ulower(text) = ?", (text.lower(),)):
        raise WatchError(t("watch.exists"))
    item_id = db.execute("INSERT INTO watch_items(text, created_at) VALUES(?, ?)", (text, db.now_iso()))
    return _view(db.query_one("SELECT * FROM watch_items WHERE id = ?", (item_id,)))


def delete(item_id: int) -> None:
    db.execute("DELETE FROM watch_items WHERE id = ?", (item_id,))


def save_result(item: dict, result: dict) -> None:
    """`changed`: the status is not the one of the previous check."""
    previous = item["result"]
    result["changed"] = bool(previous) and previous["status"] != result["status"]
    db.execute(
        "UPDATE watch_items SET result = ?, checked_at = ?, error = NULL WHERE id = ?",
        (json.dumps(result, ensure_ascii=False), db.now_iso(), item["id"]),
    )


class WatchRunner:
    def __init__(self, llm: LLMService) -> None:
        self.llm = llm
        self.running = False
        self.done = 0
        self.total = 0
        self.pending: set[int] = set()  # items of the current run not checked yet
        self._task: asyncio.Task | None = None

    def state(self) -> dict[str, Any]:
        return {"running": self.running, "done": self.done, "total": self.total, "pending": sorted(self.pending)}

    def start(self, item_id: int | None = None) -> None:
        """Check all items, or only the given one."""
        if self.running:
            raise WatchError(t("watch.running"))
        chosen = [item for item in items() if item_id is None or item["id"] == item_id]
        if not chosen:
            raise WatchError(t("watch.empty"))
        self.running, self.done, self.total = True, 0, len(chosen)
        self.pending = {item["id"] for item in chosen}
        # The task inherits the request's language (context variable).
        self._task = asyncio.create_task(self._run(chosen))

    async def cancel(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self, chosen: list[dict]) -> None:
        slots = asyncio.Semaphore(settings.llm_concurrency)

        async def one(item: dict) -> None:
            async with slots:
                try:
                    save_result(item, await self.check(http, item["text"]))
                except Exception as e:  # noqa: BLE001 — one item must not stop the others; the last result is kept
                    if not isinstance(e, (WatchError, LLMError)):
                        log.exception("watch check failed")
                    db.execute("UPDATE watch_items SET error = ? WHERE id = ?", (str(e) or repr(e), item["id"]))
            self.done += 1
            self.pending.discard(item["id"])

        try:
            async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT, follow_redirects=True) as http:
                await asyncio.gather(*(one(item) for item in chosen))
        finally:
            self.running, self.pending = False, set()

    async def check(self, http: httpx.AsyncClient, text: str) -> dict:
        today = datetime.now(settings.timezone).date().isoformat()
        queries = await self.llm.watch_queries(text, today)
        answers = await asyncio.gather(*(search(http, q["query"], q["lang"]) for q in queries), return_exceptions=True)
        found = [x for x in answers if not isinstance(x, BaseException)]
        if not found:
            raise answers[0]
        results = merge_results(found, settings.watch_max_results)
        while True:
            try:
                verdict = await self.llm.watch_verdict(text, today, results)
                break
            except LLMContextOverflow:
                if len(results) <= MIN_RESULTS:
                    raise
                results = results[:max(MIN_RESULTS, len(results) // 2)]
        numbers = [n for n in dict.fromkeys(verdict.pop("sources")) if 1 <= n <= len(results)]
        return {
            **verdict,
            "sources": [{k: results[n - 1][k] for k in ("title", "link", "source", "date")} for n in numbers],
            "queries": [q["query"] for q in queries],
        }


