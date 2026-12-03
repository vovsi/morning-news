"""LM Studio client (OpenAI-compatible API): preference summarizing and news filtering."""
import json
import logging
import re
from typing import Any

import httpx

from . import db
from .config import settings
from .db import Decision, SettingKey

log = logging.getLogger("morning-news.llm")

THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.S)
JSON_RE = re.compile(r"\{.*\}", re.S)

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
    "Ты — фильтр персональной новостной ленты. Тебе дают пронумерованные правила пользователя "
    "о том, какие новости скрывать (правила могут содержать исключения — когда новость нужно показать), "
    "и одну новость из Telegram-канала.\n"
    "Реши, скрыть новость (hide) или показать (show):\n"
    "- hide — только если новость явно подпадает под какое-то правило и НЕ подпадает под его исключение;\n"
    "- show — во всех остальных случаях, а также если сомневаешься.\n"
    "Ответь строго JSON: {\"decision\": \"show\" | \"hide\", \"rule\": номер сработавшего правила или 0, "
    "\"reason\": \"краткое объяснение на русском, до 15 слов\"}."
)

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": [Decision.SHOW, Decision.HIDE]},
        "rule": {"type": "integer"},
        "reason": {"type": "string"},
    },
    "required": ["decision", "rule", "reason"],
    "additionalProperties": False,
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

    async def decide(self, text: str, channel_title: str, rules: list[str]) -> tuple[str, str]:
        rules_text = "\n".join(f"{i}. {rule}" for i, rule in enumerate(rules, 1))
        user = (
            f"ПРАВИЛА:\n{rules_text}\n\n"
            f"НОВОСТЬ (канал «{channel_title}»):\n\"\"\"\n{text[:settings.llm_max_post_chars]}\n\"\"\""
        )
        raw = await self.chat(DECISION_SYSTEM, user, DECISION_SCHEMA)
        return self._parse_decision(raw, rules)

    @staticmethod
    def _parse_decision(raw: str, rules: list[str]) -> tuple[str, str]:
        match = JSON_RE.search(raw)
        if match:
            try:
                data = json.loads(match.group(0))
                decision = str(data.get("decision", "")).lower().strip()
                reason = str(data.get("reason", "")).strip()
                rule_no = data.get("rule")
                if isinstance(rule_no, int) and 1 <= rule_no <= len(rules) and decision == Decision.HIDE:
                    reason = f"Правило {rule_no}: {reason}" if reason else f"Правило {rule_no}"
                if decision in (Decision.SHOW, Decision.HIDE):
                    return decision, reason
            except (ValueError, AttributeError):
                pass
        lowered = raw.lower()
        if '"hide"' in lowered or lowered.startswith(Decision.HIDE):
            return Decision.HIDE, raw[:200]
        if '"show"' in lowered or lowered.startswith(Decision.SHOW):
            return Decision.SHOW, raw[:200]
        raise LLMError(f"Не удалось разобрать ответ нейросети: {raw[:200]}")
