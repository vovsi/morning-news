"""LM Studio client (OpenAI-compatible API): preference summarizing and news filtering."""
import logging
import re
from typing import Any

import httpx

from . import db
from .config import settings
from .db import RuleKind, SettingKey
from .rules import RELEVANCE_MAX, RELEVANCE_MIN, Verdict, VerdictError, parse_verdict

log = logging.getLogger("morning-news.llm")

THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.S)

PREFERENCE_SYSTEM = (
    "Ты помогаешь настроить фильтр новостной ленты из Telegram-каналов. "
    "Пользователь своими словами описывает, какие новости или темы он НЕ хочет видеть "
    "(или хочет видеть только при определённых условиях). "
    "Сформулируй из этого ОДНО краткое и точное правило фильтрации на русском языке: "
    "одно предложение до 35 слов, начинающееся со слова «Скрывать». "
    "Обязательно сохрани все условия и исключения дословно по смыслу: места, районы, улицы, "
    "имена, компании, случаи, когда новость всё-таки нужно показать (формулируй их через «кроме»). "
    "Ничего не добавляй от себя. Ответь только текстом правила, без кавычек и пояснений."
)

DECISION_SYSTEM = (
    "Ты — фильтр персональной новостной ленты. Тебе дают правила пользователя о том, какие новости "
    "скрывать (у каждого правила номер в квадратных скобках; правила могут содержать исключения — "
    "когда новость нужно показать), сведения о пользователе (если есть) и одну новость из Telegram-канала.\n"
    "1. matched_rule_ids — номера правил, под которые новость явно подпадает с учётом их исключений. "
    "Если не подпадает ни под одно или сомневаешься — пустой список.\n"
    "2. personal_relevance — от 0 до 10: насколько новость касается пользователя лично "
    "(его адреса, района, улицы, города, работы, компании, близких — по сведениям о пользователе). "
    "0 — не касается или сведений нет, 10 — напрямую касается его (например, отключение воды на его улице).\n"
    "Ответь строго JSON: {\"matched_rule_ids\": [номера], \"personal_relevance\": число 0-10, "
    "\"reason\": \"краткое объяснение на русском, до 15 слов\"}."
)

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "matched_rule_ids": {"type": "array", "items": {"type": "integer"}},
        "personal_relevance": {"type": "integer", "minimum": RELEVANCE_MIN, "maximum": RELEVANCE_MAX},
        "reason": {"type": "string"},
    },
    "required": ["matched_rule_ids", "personal_relevance", "reason"],
    "additionalProperties": False,
}

SUGGEST_SYSTEM = (
    "Ты помогаешь настроить фильтр новостной ленты из Telegram-каналов. Пользователь нажал "
    "«Не показывать похожее» на новости и уточнил, что именно ему не интересно. "
    "Сформулируй ОДНО короткое правило на русском, которое начинается с «Не показывать:» "
    "и занимает не больше 20 слов. Обобщи до категории, а не до конкретного события "
    "(в скобках можно привести 2–3 примера), например: "
    "«Не показывать: происшествия (пожары, ДТП) вне моего района». "
    "Если в сведениях о пользователе есть его район, город или работа и тема может касаться его лично, "
    "добавь исключение («кроме …» / «вне моего района»). Ответь только текстом правила, без кавычек."
)

SUGGEST_HINTS = {
    RuleKind.TOPIC: "Скрывать эту ТЕМУ (о чём новость), из любых каналов.",
    RuleKind.SOURCE: "Скрывать новости ЭТОГО ИСТОЧНИКА — канала «{channel}»; назови канал в правиле.",
    RuleKind.TYPE: "Скрывать такой ТИП/ФОРМАТ новостей (реклама, розыгрыш, опрос, анонс, подборка, "
                   "гороскоп, поздравление и т.п.), независимо от темы.",
}


class LLMError(Exception):
    pass


def _clean(text: str) -> str:
    return THINK_RE.sub("", text or "").strip()


class LLMService:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=settings.llm_timeout)

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings.lmstudio_api_key}"} if settings.lmstudio_api_key else {}

    async def models(self) -> list[dict[str, Any]]:
        """Models known to LM Studio with load state (native API, falls back to OpenAI one)."""
        native = re.sub(r"/v1$", "", settings.lmstudio_url) + "/api/v0/models"
        try:
            r = await self._http.get(native, headers=self._headers, timeout=10)
            if r.status_code == 200:
                return [
                    {"id": m["id"], "loaded": m.get("state") == "loaded", "type": m.get("type")}
                    for m in r.json().get("data", [])
                    if m.get("type") != "embeddings"
                ]
            r = await self._http.get(f"{settings.lmstudio_url}/models", headers=self._headers, timeout=10)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise LLMError(f"LM Studio недоступна ({settings.lmstudio_url}): {e}") from e
        return [
            {"id": m["id"], "loaded": None, "type": None}
            for m in r.json().get("data", [])
            if "embed" not in m["id"].lower()
        ]

    async def current_model(self) -> str:
        chosen = db.get_setting(SettingKey.LLM_MODEL) or settings.lmstudio_model
        if chosen:
            return chosen
        models = await self.models()
        loaded = [m for m in models if m["loaded"]]
        if loaded:
            return loaded[0]["id"]
        if models:
            return models[0]["id"]
        raise LLMError("В LM Studio нет ни одной модели — загрузите модель")

    async def status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "url": settings.lmstudio_url,
            "online": False,
            "models": [],
            "model": None,
            "selected": db.get_setting(SettingKey.LLM_MODEL),
            "env_model": settings.lmstudio_model or None,
            "concurrency": settings.llm_concurrency,
            "error": None,
        }
        try:
            result["models"] = await self.models()
            result["online"] = True
            result["model"] = await self.current_model()
        except LLMError as e:
            result["error"] = str(e)
        return result

    async def chat(self, system: str, user: str, schema: dict | None = None, max_tokens: int | None = None) -> str:
        payload: dict[str, Any] = {
            "model": await self.current_model(),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "stream": False,
        }
        if schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        url = f"{settings.lmstudio_url}/chat/completions"
        try:
            r = await self._http.post(url, json=payload, headers=self._headers)
            if r.status_code == 400 and schema:
                # Model/runtime without structured output support — ask for plain JSON.
                payload.pop("response_format")
                r = await self._http.post(url, json=payload, headers=self._headers)
        except httpx.HTTPError as e:
            raise LLMError(f"LM Studio недоступна: {e!r}") from e
        if r.status_code >= 400:
            raise LLMError(f"LM Studio вернула {r.status_code}: {r.text[:300]}")
        try:
            content = r.json()["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, ValueError) as e:
            raise LLMError(f"Неожиданный ответ LM Studio: {r.text[:300]}") from e
        return _clean(content)

    async def summarize_preference(self, text: str) -> str:
        rule = await self.chat(PREFERENCE_SYSTEM, text.strip(), max_tokens=settings.llm_max_tokens)
        rule = rule.strip().strip("\"«»").strip()
        if not rule:
            raise LLMError("Нейросеть вернула пустой ответ")
        return rule

    async def suggest_rule(self, kind: str, text: str, channel_title: str, profile: str | None) -> str:
        user = (
            f"ЧТО СКРЫВАТЬ: {SUGGEST_HINTS[kind].format(channel=channel_title)}\n"
            f"{_profile_block(profile)}"
            f"НОВОСТЬ (канал «{channel_title}»):\n\"\"\"\n{text[:settings.llm_max_post_chars] or '(без текста)'}\n\"\"\""
        )
        rule = (await self.chat(SUGGEST_SYSTEM, user)).strip().strip("\"«»").strip()
        if not rule:
            raise LLMError("Нейросеть вернула пустой ответ")
        return rule

    async def decide(self, text: str, channel_title: str, rules: list[dict], profile: str | None) -> Verdict:
        """Ask which rules match the item and how personally relevant it is.

        `rules` are rows with `id` and `rule`; the LLM refers to them by id.
        """
        rules_text = "\n".join(f"[{rule['id']}] {rule['rule']}" for rule in rules)
        user = (
            f"ПРАВИЛА:\n{rules_text}\n\n"
            f"{_profile_block(profile)}"
            f"НОВОСТЬ (канал «{channel_title}»):\n\"\"\"\n{text[:settings.llm_max_post_chars]}\n\"\"\""
        )
        raw = await self.chat(DECISION_SYSTEM, user, DECISION_SCHEMA)
        try:
            return parse_verdict(raw)
        except VerdictError as e:
            raise LLMError(f"Не удалось разобрать ответ нейросети: {e}") from e


def _profile_block(profile: str | None) -> str:
    profile = (profile or "").strip()
    return f"О ПОЛЬЗОВАТЕЛЕ:\n{profile}\n\n" if profile else ""
