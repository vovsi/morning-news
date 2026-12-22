"""Watch page: things the user waits for ("season 3 of …", "can I buy …") checked with a web search.

For every item the AI makes search queries, Google News and the web (Tavily, needs a key) are searched and the AI answers from the results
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
from .db import WatchUnseen
from .i18n import t
from .llm import WATCH_HAPPENED, LLMContextOverflow, LLMError, LLMService

log = logging.getLogger("morning-news.watch")

NEWS_URL = "https://news.google.com/rss/search"
TAVILY_URL = "https://api.tavily.com/search"
# Too many requests, the plan's or the key's credits are used up.
TAVILY_LIMIT_CODES = (429, 432, 433)
WEB_RESULTS = 10
SNIPPET_CHARS = 500
SEARCH_TIMEOUT = 20
MAX_TEXT_CHARS = 300
# The answer is not asked for with fewer results than this when they don't fit into the model context.
MIN_RESULTS = 3
# Google's interface language and country of a query's language.
LOCALES = {"en": ("en-US", "US"), "ru": ("ru", "UA"), "uk": ("uk", "UA")}
WORD_RE = re.compile(r"\w+")


class WatchError(Exception):
    pass


def _day(value: Any) -> str:
    """"Thu, 10 Dec 2026 08:00:00 GMT" → "2026-12-10"; empty if there is no date."""
    try:
        return parsedate_to_datetime(value or "").date().isoformat()
    except (ValueError, TypeError):
        return ""


def parse_news(xml: str) -> list[dict]:
    """Google News RSS → [{"title", "link", "source", "date", "snippet"}]."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise WatchError(t("watch.search_failed", error=e)) from e
    result = []
    for item in root.iter("item"):
        source = (item.findtext("source") or "").strip()
        result.append({
            "title": (item.findtext("title") or "").strip().removesuffix(f" - {source}"),
            "link": (item.findtext("link") or "").strip(),
            "source": source, "date": _day(item.findtext("pubDate")), "snippet": "",
        })
    return result


def parse_tavily(data: dict) -> list[dict]:
    """Web results from Tavily, in the same form as parse_news."""
    return [
        {
            "title": str(x.get("title") or "").strip(),
            "link": str(x.get("url") or "").strip(),
            "source": httpx.URL(x["url"]).host.removeprefix("www.") if x.get("url") else "",
            "date": _day(x.get("published_date")),
            "snippet": " ".join(str(x.get("content") or "").split())[:SNIPPET_CHARS],
        }
        for x in data.get("results") or []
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


def _http_error(e: Exception) -> str:
    return f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else repr(e)


async def search_news(http: httpx.AsyncClient, query: str, lang: str) -> list[dict]:
    hl, gl = LOCALES[lang]
    try:
        r = await http.get(NEWS_URL, params={"q": query, "hl": hl, "gl": gl, "ceid": f"{gl}:{lang}"})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise WatchError(t("watch.search_failed", error=_http_error(e))) from e
    return parse_news(r.text)


async def search_web(http: httpx.AsyncClient, query: str) -> list[dict]:
    try:
        r = await http.post(
            TAVILY_URL, headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
            json={"query": query, "search_depth": "basic", "max_results": WEB_RESULTS, "include_published_date": True},
        )
        if r.status_code == httpx.codes.UNAUTHORIZED:
            raise WatchError(t("watch.web_bad_key"))
        if r.status_code in TAVILY_LIMIT_CODES:
            raise WatchError(t("watch.web_limit"))
        r.raise_for_status()
        return parse_tavily(r.json())
    except (httpx.HTTPError, ValueError) as e:
        raise WatchError(t("watch.web_failed", error=_http_error(e))) from e


async def search(http: httpx.AsyncClient, queries: list[dict]) -> tuple[list[dict], str | None]:
    """Results of the web (if there is a key) and Google News together, and why the web search failed, if it did.

    One of the two is enough; an error is raised only when nothing could be searched.
    """
    web = [search_web(http, q["query"]) for q in queries] if settings.tavily_api_key else []
    news = [search_news(http, q["query"], q["lang"]) for q in queries]
    answers = await asyncio.gather(*web, *news, return_exceptions=True)
    failed = [x for x in answers if isinstance(x, BaseException)]
    if len(failed) == len(answers):
        raise failed[0]
    web_error = next((str(x) for x in answers[:len(web)] if isinstance(x, BaseException)), None)
    if web_error:
        log.warning("web search failed: %s", web_error)
    # Web results come first: they have text, news are headlines only.
    return merge_results([x for x in answers if not isinstance(x, BaseException)], settings.watch_max_results), web_error


def is_finished(result: dict | None) -> bool:
    return bool(result) and result["status"] == WATCH_HAPPENED and bool(result["sources"])


def _view(row: dict) -> dict:
    """`finished`: it has happened and the search confirms it, so it is not searched for any more."""
    result = json.loads(row["result"]) if row["result"] else None
    return {**row, "result": result, "finished": is_finished(result)}


def checked_today(item: dict) -> bool:
    """Already searched for this local day. A check without the web search (it failed) doesn't count."""
    if not item["result"] or item["result"].get("web_error"):
        return False
    checked = datetime.fromisoformat(item["checked_at"]).astimezone(settings.timezone)
    return checked.date() == datetime.now(settings.timezone).date()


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
    unseen = item["unseen"]
    if is_finished(result) != is_finished(previous):
        unseen = WatchUnseen.YES if is_finished(result) else WatchUnseen.NO
    db.execute(
        "UPDATE watch_items SET result = ?, checked_at = ?, error = NULL, unseen = ? WHERE id = ?",
        (json.dumps(result, ensure_ascii=False), db.now_iso(), unseen, item["id"]),
    )


def unseen_count() -> int:
    """Things that have happened and the user doesn't know it yet."""
    return db.query_one("SELECT COUNT(*) AS n FROM watch_items WHERE unseen = ?", (WatchUnseen.YES,))["n"]


def mark_seen(item_ids: list[int]) -> None:
    with db.transaction() as conn:
        conn.executemany("UPDATE watch_items SET unseen = ? WHERE id = ?", [(WatchUnseen.NO, i) for i in item_ids])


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

    def start(self, item_id: int | None = None) -> bool:
        """Check all items that are neither finished nor checked today, or only the given one, whatever it is.

        False: nothing to do, everything has been checked today.
        """
        if self.running:
            raise WatchError(t("watch.running"))
        known = items()
        chosen = [item for item in known if (not item["finished"] if item_id is None else item["id"] == item_id)]
        if not chosen:
            raise WatchError(t("watch.all_finished" if known and item_id is None else "watch.empty"))
        if item_id is None:
            chosen = [item for item in chosen if not checked_today(item)]
            if not chosen:
                return False
        self.running, self.done, self.total = True, 0, len(chosen)
        self.pending = {item["id"] for item in chosen}
        # The task inherits the request's language (context variable).
        self._task = asyncio.create_task(self._run(chosen))
        return True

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
        results, web_error = await search(http, queries)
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
            "web_error": web_error,
        }


