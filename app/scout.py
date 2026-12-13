"""New model scout: finds newer LM Studio models on Hugging Face that likely suit this Mac better.

Nothing is downloaded. A model is a candidate when it is newer than the model in use, fits in memory,
is fast (MoE or few active parameters) and is popular. That says "likely better", not "better":
only a test on the user's own news proves it.
"""
import asyncio
import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from . import db
from .config import settings
from .db import SettingKey

log = logging.getLogger("morning-news.scout")

HF_API = "https://huggingface.co/api/models"
HF_URL = "https://huggingface.co/"
# Models that can answer text; embeddings, speech and image generation are skipped.
TEXT_PIPELINES = ("text-generation", "image-text-to-text", "any-to-any")
# How many newest MLX models of one author one check reads.
LIST_LIMIT = 100
# A candidate has at least this share of the parameters of the model in use: a much smaller model is no upgrade.
MIN_PARAMS_RATIO = 0.7
# How often the background loop wakes up to see whether a check is due.
LOOP_SLEEP_SECONDS = 6 * 3600

# "Qwen4-35B-A3B-MLX-4bit" → family "Qwen4-35B-A3B", 4 bits.
MLX_RE = re.compile(r"^(?P<family>.+?)-MLX-(?P<bits>\d+)bit$", re.I)
# "35B" in "Qwen4-35B-A3B", but not "3B" of "A3B" or "4B" of "E4B".
TOTAL_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)B(?![A-Za-z])")
# Active parameters of a MoE model: "A3B".
ACTIVE_RE = re.compile(r"-A(\d+(?:\.\d+)?)B(?![A-Za-z])")
# Suffixes of a local LM Studio model id that are not part of the model's name.
LOCAL_SUFFIX_RE = re.compile(r"(-mlx(-\d+bit)?|-gguf|-\d+bit|@.*)$", re.I)


@dataclass
class Candidate:
    id: str
    family: str
    bits: int
    size_gb: float | None
    total_b: float | None
    active_b: float | None
    moe: bool
    downloads: int
    likes: int
    created_at: str
    url: str
    installed: bool = False


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", name.lower())


def local_name(model_id: str) -> str:
    """'qwen/qwen3.5-35b-a3b' or 'lmstudio-community/Qwen3.5-35B-A3B-MLX-4bit' → 'qwen3.5-35b-a3b'."""
    name = model_id.rsplit("/", 1)[-1]
    while True:
        stripped = LOCAL_SUFFIX_RE.sub("", name)
        if stripped == name:
            return name
        name = stripped


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _total_params_b(family: str, model: dict) -> float | None:
    from_name = params_of_name(family)
    if from_name:
        return from_name
    total = (model.get("safetensors") or {}).get("total")
    return round(total / 1e9, 1) if total else None


def params_of_name(name: str) -> float | None:
    """Total parameters, billions, from a model name: 'qwen3.5-35b-a3b' → 35."""
    found = TOTAL_RE.findall(name.upper())
    return float(found[-1]) if found else None


def candidate_of(model: dict, baseline: datetime, current: str | None) -> Candidate | None:
    """A Hugging Face model as a candidate, or None when it fails a check that needs no size."""
    repo = model.get("id", "")
    match = MLX_RE.match(repo.rsplit("/", 1)[-1])
    if not match or int(match["bits"]) != settings.model_scout_bits:
        return None
    if model.get("pipeline_tag") not in TEXT_PIPELINES:
        return None
    created = _parse_date(model.get("createdAt"))
    if not created or created <= baseline:
        return None
    if (model.get("downloads") or 0) < settings.model_scout_min_downloads:
        return None
    family = match["family"]
    if current and _norm(family) == _norm(current):
        return None
    active = ACTIVE_RE.search(family)
    active_b = float(active[1]) if active else None
    moe = active_b is not None or "moe" in (model.get("tags") or [])
    total_b = _total_params_b(family, model)
    current_b = params_of_name(current) if current else None
    if current_b and (total_b is None or total_b < current_b * MIN_PARAMS_RATIO):
        return None
    # Speed: a MoE model without "A…B" in its name is taken as fast, its active parameters are unknown.
    speed_b = active_b if moe else total_b
    if speed_b is not None and speed_b > settings.model_scout_max_active_b:
        return None
    if speed_b is None and not moe:
        return None
    return Candidate(
        id=repo, family=family, bits=int(match["bits"]), size_gb=None, total_b=total_b, active_b=active_b,
        moe=moe, downloads=model.get("downloads") or 0, likes=model.get("likes") or 0,
        created_at=created.isoformat(), url=HF_URL + repo,
    )


def fits(candidate: Candidate) -> bool:
    return candidate.size_gb is not None and candidate.size_gb <= settings.model_scout_max_gb


def mark_installed(candidates: list[Candidate], local_ids: list[str]) -> None:
    local = {_norm(local_name(i)) for i in local_ids}
    for c in candidates:
        c.installed = _norm(c.family) in local


class ModelScout:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=30, headers={"User-Agent": "morning-news"})
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def _get(self, url: str, params: Any = None) -> Any:
        r = await self._http.get(url, params=params)
        r.raise_for_status()
        return r.json()

    async def _baseline(self, current: str | None) -> tuple[datetime, str | None]:
        """Release date of the model in use (its oldest repo on Hugging Face), else the lookback period."""
        if current:
            found = await self._get(HF_API, {
                "search": current, "sort": "createdAt", "direction": 1, "limit": 1, "expand[]": "createdAt",
            })
            date = _parse_date(found[0].get("createdAt")) if found else None
            if date:
                return date, found[0]["id"]
        return datetime.now(timezone.utc) - timedelta(days=settings.model_scout_lookback_days), None

    async def _size_gb(self, repo: str) -> float | None:
        data = await self._get(f"{HF_API}/{repo}", {"expand[]": "usedStorage"})
        size = data.get("usedStorage")
        return round(size / 1e9, 1) if size else None

    async def find(self, current_id: str | None, local_ids: list[str]) -> dict[str, Any]:
        current = local_name(current_id) if current_id else None
        baseline, baseline_repo = await self._baseline(current)
        candidates: list[Candidate] = []
        for author in settings.model_scout_authors:
            models = await self._get(HF_API, [
                ("author", author), ("search", "MLX"), ("sort", "createdAt"), ("direction", "-1"),
                ("limit", str(LIST_LIMIT)),
                *[("expand[]", f) for f in ("createdAt", "likes", "downloads", "safetensors", "tags", "pipeline_tag")],
            ])
            candidates += [c for m in models if (c := candidate_of(m, baseline, current))]
        for c in candidates:
            c.size_gb = await self._size_gb(c.id)
        candidates = [c for c in candidates if fits(c)]
        mark_installed(candidates, local_ids)
        candidates.sort(key=lambda c: c.downloads, reverse=True)
        return {
            "current": current_id,
            "baseline": baseline.isoformat(),
            "baseline_repo": baseline_repo,
            "candidates": [asdict(c) for c in candidates],
        }

    async def check(self, current_id: str | None, local_ids: list[str]) -> dict[str, Any]:
        async with self._lock:
            result: dict[str, Any] = {"checked_at": db.now_iso(), "error": None}
            try:
                result |= await self.find(current_id, local_ids)
            except (httpx.HTTPError, ValueError, KeyError) as e:
                log.warning("model scout failed: %s", e)
                previous = load()
                result |= {k: previous.get(k) for k in ("current", "baseline", "baseline_repo", "candidates")}
                result["error"] = str(e) or type(e).__name__
            db.set_setting(SettingKey.MODEL_SCOUT, json.dumps(result, ensure_ascii=False))
            log.info("model scout: %d candidates", len(result.get("candidates") or []))
            return result

    def due(self) -> bool:
        checked = _parse_date(load().get("checked_at"))
        return not checked or datetime.now(timezone.utc) - checked >= timedelta(days=settings.model_scout_interval_days)


def load() -> dict[str, Any]:
    raw = db.get_setting(SettingKey.MODEL_SCOUT)
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def dismissed() -> list[str]:
    raw = db.get_setting(SettingKey.MODEL_SCOUT_DISMISSED)
    try:
        return json.loads(raw) if raw else []
    except ValueError:
        return []


def dismiss(model_id: str) -> None:
    ids = dismissed()
    if model_id not in ids:
        db.set_setting(SettingKey.MODEL_SCOUT_DISMISSED, json.dumps(ids + [model_id]))


def view(running: bool) -> dict[str, Any]:
    """State for the UI: the last check without the candidates the user dismissed."""
    state = load()
    hidden = set(dismissed())
    candidates = [c for c in state.get("candidates") or [] if c["id"] not in hidden]
    return {
        "checked_at": state.get("checked_at"),
        "error": state.get("error"),
        "current": state.get("current"),
        "baseline": state.get("baseline"),
        "baseline_repo": state.get("baseline_repo"),
        "candidates": candidates,
        "dismissed": len(hidden),
        "running": running,
        "criteria": {
            "max_gb": settings.model_scout_max_gb,
            "bits": settings.model_scout_bits,
            "max_active_b": settings.model_scout_max_active_b,
            "min_downloads": settings.model_scout_min_downloads,
            "interval_days": settings.model_scout_interval_days,
            "authors": list(settings.model_scout_authors),
        },
    }
