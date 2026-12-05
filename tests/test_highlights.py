""""Most important" block: LLM pick of the feed's news, cached per digest for the news it was made from."""
import asyncio
import json

import pytest

from app import db, main
from app.db import Decision, DigestStatus
from app.llm import LLMService


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.execute("DELETE FROM digests")
    yield
    db.close()


def _pick(answer: dict, items: list[dict], limit: int = 5):
    service = LLMService()

    async def fake_chat(system, user, schema=None, max_tokens=None):
        return json.dumps(answer, ensure_ascii=False)

    service.chat = fake_chat
    try:
        return asyncio.run(service.highlights(items, None, limit))
    finally:
        asyncio.run(service.close())


NEWS = [{"id": n, "channel": "Канал", "text": f"Новость {n}"} for n in (1, 2, 3)]


def test_pick_drops_unknown_repeated_and_empty():
    answer = {"items": [
        {"id": 2, "category": "alert", "importance": 5, "title": "«Тревога в городе»"},
        {"id": 9, "category": "alert", "importance": 5, "title": "Выдуманная"},
        {"id": 2, "category": "alert", "importance": 5, "title": "Повтор"},
        {"id": 3, "category": "rules", "importance": 4, "title": "  "},
        {"id": 1, "category": "rules", "importance": 4, "title": "Отключение воды"},
    ]}
    assert _pick(answer, NEWS) == [{"id": 2, "title": "Тревога в городе"}, {"id": 1, "title": "Отключение воды"}]


def test_pick_drops_ads_minor_and_unimportant():
    answer = {"items": [
        {"id": 1, "category": "ad", "importance": 5, "title": "Подключите карту дронов"},
        {"id": 2, "category": "markets", "importance": 4, "title": "Акции упали"},
        {"id": 3, "category": "state", "importance": 2, "title": "Реформа образования"},
    ]}
    assert _pick(answer, NEWS) == []


def test_promo_post_with_invite_links():
    promo = '<a href="https://t.me/+XboBOerPk">Київ</a> <a href="https://t.me/+Cyq5xdbM">Львів</a>'
    assert main._is_promo(promo)
    assert not main._is_promo('Новость <a href="https://t.me/+XboBOerPk">канал</a> @banksta')
    assert not main._is_promo(None)


def test_pick_is_sorted_by_importance():
    answer = {"items": [
        {"id": 1, "category": "rules", "importance": 3, "title": "Тарифы"},
        {"id": 2, "category": "alert", "importance": 5, "title": "Тревога"},
        {"id": 3, "category": "services", "importance": 3, "title": "Нет воды"},
    ]}
    assert [x["id"] for x in _pick(answer, NEWS)] == [2, 1, 3]


def test_pick_is_cut_to_limit():
    answer = {"items": [{"id": n, "category": "alert", "importance": 5, "title": f"Важно {n}"} for n in (3, 1, 2)]}
    assert [x["id"] for x in _pick(answer, NEWS, limit=2)] == [3, 1]


def _digest_with_items(n: int) -> tuple[int, list[int]]:
    digest_id = db.execute(
        "INSERT INTO digests(status, period_from, period_to, started_at) VALUES(?, ?, ?, ?)",
        (DigestStatus.DONE, db.now_iso(), db.now_iso(), db.now_iso()),
    )
    ids = [
        db.execute(
            "INSERT INTO digest_items(digest_id, channel_title, message_id, posted_at, text_html, decision) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (digest_id, "Канал", k, db.now_iso(), f"Новость {k}", Decision.SHOW),
        )
        for k in range(n)
    ]
    return digest_id, ids


def test_endpoint_caches_and_reuses_pick_for_fewer_news(monkeypatch):
    digest_id, ids = _digest_with_items(5)
    calls = []

    async def fake_highlights(items, profile, limit):
        calls.append([item["id"] for item in items])
        return [{"id": items[0]["id"], "title": "Первая"}, {"id": items[1]["id"], "title": "Вторая"}]

    monkeypatch.setattr(main.llm, "highlights", fake_highlights)
    ask = lambda item_ids: asyncio.run(main.digests_highlights(digest_id, main.HighlightsIn(item_ids=item_ids)))

    first = ask(ids)
    assert [x["id"] for x in first["items"]] == ids[:2]
    assert ask(ids) == first
    # A picked news was read: the rest of the pick is reused without asking the LLM.
    assert [x["id"] for x in ask(ids[1:])["items"]] == [ids[1]]
    assert len(calls) == 1
    # All picked news are gone: a new pick from what is left.
    assert [x["id"] for x in ask(ids[2:])["items"]] == ids[2:4]
    assert calls[-1] == ids[2:]
    # Fewer than 3 news: nothing to pick from, no LLM call.
    assert ask(ids[3:]) == {"items": []}
    assert len(calls) == 2
