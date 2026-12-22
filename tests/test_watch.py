"""Watch page: parsing Google results, merging queries, status changes, a whole check with a fake AI and search."""
import asyncio
import dataclasses
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import db, watch
from app.i18n import Lang, set_lang, t
from app.llm import LLMService

RSS = """<rss><channel><item><title>Season 3 is out - The Site</title><link>https://news.google.com/a</link>
<pubDate>Thu, 10 Dec 2026 08:00:00 GMT</pubDate><source url="https://s.com">The Site</source></item></channel></rss>"""


@pytest.fixture(autouse=True)
def database():
    set_lang(Lang.RU)
    db.connect()
    db.execute("DELETE FROM watch_items")
    yield
    db.close()


def entry(title, link="https://x.com/1"):
    return {"title": title, "link": link, "source": "x.com", "date": "", "snippet": ""}


def test_news_feed_is_parsed():
    assert watch.parse_news(RSS) == [{
        "title": "Season 3 is out", "link": "https://news.google.com/a", "source": "The Site",
        "date": "2026-12-10", "snippet": "",
    }]
    with pytest.raises(watch.WatchError):
        watch.parse_news("<html>oops")


def test_results_of_queries_take_turns_without_repeats_and_bad_links():
    merged = watch.merge_results([[entry("A"), entry("B")], [entry("a!"), entry("C"), entry("D", "javascript:1")]], 10)
    assert [x["title"] for x in merged] == ["A", "B", "C"]
    assert watch.merge_results([], 10) == []


def test_add_rejects_empty_and_repeated():
    assert watch.add("  3 сезон   сериала ")["text"] == "3 сезон сериала"
    for text in ("  ", "3 Сезон сериала", "x" * 301):
        with pytest.raises(watch.WatchError):
            watch.add(text)


def run_check(monkeypatch, status, fail=False, sources="[1, 1, 9]"):
    async def chat(self, system, user, schema=None, max_tokens=None):
        if "queries" in schema["properties"]:
            return '{"queries": [{"query": "q", "lang": "en"}]}'
        assert "[1] 2026-12-10 · The Site · Season 3 is out" in user
        return f'{{"answer": "Да", "status": "{status}", "when": "", "sources": {sources}}}'

    async def search(http, queries):
        if fail:
            raise watch.WatchError("down")
        return watch.parse_news(RSS), None

    monkeypatch.setattr(LLMService, "chat", chat)
    monkeypatch.setattr(watch, "search", search)

    async def main():
        runner = watch.WatchRunner(LLMService())
        runner.start(watch.items()[0]["id"])
        with pytest.raises(watch.WatchError):
            runner.start()
        await runner._task
        assert not runner.running and runner.done == 1

    asyncio.run(main())
    return watch.items()[0]


def test_check_saves_the_answer_and_marks_a_changed_status(monkeypatch):
    watch.add("Сезон 3")
    first = run_check(monkeypatch, "not_yet")
    assert first["result"]["status"] == "not_yet" and not first["result"]["changed"]
    assert [s["title"] for s in first["result"]["sources"]] == ["Season 3 is out"]
    assert run_check(monkeypatch, "happened")["result"]["changed"]
    assert not run_check(monkeypatch, "happened")["result"]["changed"]


def test_failed_check_keeps_the_last_answer(monkeypatch):
    watch.add("Сезон 3")
    run_check(monkeypatch, "happened")
    failed = run_check(monkeypatch, "not_yet", fail=True)
    assert failed["error"] == "down" and failed["result"]["status"] == "happened"


def run_search(monkeypatch, status, body, news_ok=True, key="k"):
    calls = []

    def handle(request):
        calls.append(request)
        if request.url.host == "api.tavily.com":
            return httpx.Response(status, json=body)
        return httpx.Response(200 if news_ok else 503, text=RSS)

    monkeypatch.setattr(watch, "settings", dataclasses.replace(watch.settings, tavily_api_key=key))

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            return await watch.search(http, [{"query": "q", "lang": "en"}])

    return asyncio.run(main()), calls


TAVILY = {"results": [{"title": "Buy", "url": "https://www.shop.com/x", "content": "In\n stock",
                       "published_date": "Fri, 11 Dec 2026 08:00:00 GMT"}, {"title": "Old", "url": "https://o.com", "published_date": None}]}


def test_web_and_news_results_are_combined(monkeypatch):
    (results, error), calls = run_search(monkeypatch, 200, TAVILY)
    assert error is None and [x["title"] for x in results] == ["Buy", "Season 3 is out", "Old"]
    assert results[0] == {"title": "Buy", "link": "https://www.shop.com/x", "source": "shop.com",
                          "date": "2026-12-11", "snippet": "In stock"}
    assert results[2]["date"] == ""


def test_news_only_without_a_key(monkeypatch):
    (results, error), calls = run_search(monkeypatch, 200, TAVILY, key="")
    assert error is None and len(results) == 1 and len(calls) == 1


@pytest.mark.parametrize("status, key", [(401, "watch.web_bad_key"), (432, "watch.web_limit"), (429, "watch.web_limit")])
def test_failed_web_search_leaves_news_and_tells_why(monkeypatch, status, key):
    (results, error), _ = run_search(monkeypatch, status, {"detail": {"error": "x"}})
    assert [x["title"] for x in results] == ["Season 3 is out"] and error == t(key)


def test_error_when_nothing_could_be_searched(monkeypatch):
    with pytest.raises(watch.WatchError):
        run_search(monkeypatch, 500, {}, news_ok=False)


def started_ids(item_id=None):
    async def main():
        runner = watch.WatchRunner(LLMService())
        runner.start(item_id)
        ids = runner.pending.copy()
        await runner.cancel()
        return ids

    return asyncio.run(main())


def test_what_has_happened_is_checked_only_on_request(monkeypatch):
    out = watch.add("Сезон 3")["id"]
    run_check(monkeypatch, "happened")
    with pytest.raises(watch.WatchError) as e:
        started_ids()
    assert str(e.value) == t("watch.all_finished")
    waiting = watch.add("Сезон 4")["id"]
    assert started_ids() == {waiting}
    assert started_ids(out) == {out}


def test_happened_without_sources_is_checked_again(monkeypatch):
    item = watch.add("Сезон 3")["id"]
    run_check(monkeypatch, "happened", sources="[]")
    set_checked(item, days_ago=1)
    assert started_ids() == {item}


def set_checked(item_id, days_ago):
    moment = datetime.now(timezone.utc) - timedelta(days=days_ago)
    db.execute("UPDATE watch_items SET checked_at = ? WHERE id = ?", (moment.isoformat(), item_id))


def test_checked_today_is_skipped_until_tomorrow(monkeypatch):
    item = watch.add("Сезон 3")["id"]
    run_check(monkeypatch, "not_yet")
    assert started_ids() == set()
    assert started_ids(item) == {item}  # asked for this very one
    new = watch.add("Сезон 4")["id"]
    assert started_ids() == {new}
    set_checked(item, days_ago=1)
    assert started_ids() == {item, new}


def test_day_is_local(monkeypatch):
    monkeypatch.setattr(watch, "settings", dataclasses.replace(watch.settings, timezone=ZoneInfo("Europe/Kyiv")))

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 22, 22, 30, tzinfo=timezone.utc).astimezone(tz)  # 00:30 of the 23rd in Kyiv

    monkeypatch.setattr(watch, "datetime", Now)
    item = {"result": {"web_error": None}, "checked_at": "2026-12-22T21:30:00+00:00"}  # 23:30 of the 22nd
    assert not watch.checked_today(item)
    assert watch.checked_today({**item, "checked_at": "2026-12-22T22:10:00+00:00"})


def test_check_without_the_web_is_repeated_the_same_day():
    now = datetime.now(timezone.utc).isoformat()
    assert not watch.checked_today({"result": {"web_error": "limit"}, "checked_at": now})


def test_dot_until_the_user_sees_what_has_happened(monkeypatch):
    item = watch.add("Сезон 3")["id"]
    run_check(monkeypatch, "not_yet")
    assert watch.unseen_count() == 0
    run_check(monkeypatch, "happened")
    assert watch.unseen_count() == 1
    watch.mark_seen([item])
    run_check(monkeypatch, "happened")  # nothing new: no dot again
    assert watch.unseen_count() == 0
    run_check(monkeypatch, "not_yet")
    run_check(monkeypatch, "happened")
    assert watch.unseen_count() == 1
    run_check(monkeypatch, "not_yet")
    assert watch.unseen_count() == 0
