"""Application settings loaded from environment (.env via docker compose)."""
import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _list(name: str, default: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in _env(name, default).split(",") if x.strip())


def _time(name: str, default: str) -> time:
    try:
        return time.fromisoformat(_env(name, default))
    except ValueError:
        return time.fromisoformat(default)


@dataclass(frozen=True)
class Settings:
    tg_api_id: int = _int("TG_API_ID", 0)
    tg_api_hash: str = _env("TG_API_HASH")
    tg_phone: str = _env("TG_PHONE")
    tg_password: str = _env("TG_PASSWORD")

    lmstudio_url: str = _env("LMSTUDIO_URL", "http://host.docker.internal:1234/v1").rstrip("/")
    lmstudio_model: str = _env("LMSTUDIO_MODEL")
    lmstudio_api_key: str = _env("LMSTUDIO_API_KEY", "lm-studio")
    llm_timeout: float = float(_int("LLM_TIMEOUT", 180))
    llm_concurrency: int = max(1, _int("LLM_CONCURRENCY", 1))
    llm_max_tokens: int = _int("LLM_MAX_TOKENS", 1024)
    llm_max_post_chars: int = _int("LLM_MAX_POST_CHARS", 4000)
    # Post text limit in fast filtering mode: shorter prompt, quicker answer.
    llm_fast_post_chars: int = _int("LLM_FAST_POST_CHARS", 1200)

    # Model that turns news into vectors for the learning filter systems (2.0, 3.0). Must understand the feed's languages.
    embedding_model: str = _env("EMBEDDING_MODEL", "text-embedding-bge-m3")
    embedding_chars: int = max(200, _int("EMBEDDING_CHARS", 1500))

    # Parallel Telegram requests: channels read at once, media files downloaded at once.
    tg_concurrency: int = max(1, _int("TG_CONCURRENCY", 4))
    # One Telegram request with no answer for this long fails: a request lost on a broken connection never ends.
    tg_timeout: float = float(max(10, _int("TG_TIMEOUT", 90)))

    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(_env("TZ", "UTC") or "UTC"))
    data_dir: Path = Path(_env("DATA_DIR", "/app/data"))
    keep_digests: int = max(1, _int("KEEP_DIGESTS", 7))
    # 0 = unlimited (the period boundary stops reading anyway)
    max_posts_per_channel: int = max(0, _int("MAX_POSTS_PER_CHANNEL", 0))
    # News at least this personally relevant (0–10) is never hidden by rules.
    personal_relevance_threshold: int = _int("PERSONAL_RELEVANCE_THRESHOLD", 7)
    # After this many "Wrongly hidden" the UI suggests editing or disabling the rule.
    rule_false_hides_warn: int = max(1, _int("RULE_FALSE_HIDES_WARN", 1))

    # News a day the learning filter systems (2.0–4.0) show, however many are collected. Also set in the UI.
    news_per_day: int = max(1, _int("NEWS_PER_DAY", 35))

    # "Most important" block of the feed: how many news it lists at most, and how much of each news goes to the AI.
    highlights_max: int = max(1, _int("HIGHLIGHTS_MAX", 5))
    highlights_item_chars: int = max(150, _int("HIGHLIGHTS_ITEM_CHARS", 600))

    # Weekly digest: how much of each news goes to the AI, and how many characters of news go in one request.
    weekly_news_chars: int = max(100, _int("WEEKLY_NEWS_CHARS", 280))
    weekly_part_chars: int = max(2000, _int("WEEKLY_PART_CHARS", 12000))

    # Outages page: how far back the channels are read, and how much of their text goes to the AI.
    outage_lookback_hours: int = max(1, _int("OUTAGE_LOOKBACK_HOURS", 24))
    outage_max_chars: int = max(2000, _int("OUTAGE_MAX_CHARS", 9000))
    outage_post_chars: int = max(500, _int("OUTAGE_POST_CHARS", 1800))
    outage_max_tokens: int = max(512, _int("OUTAGE_MAX_TOKENS", 2048))

    # Talks page ("what people talk about" in group chats).
    # Period read when there is no previous report, and the longest period one report covers.
    chat_default_hours: int = max(1, _int("CHAT_DEFAULT_HOURS", 24))
    chat_max_hours: int = max(1, _int("CHAT_MAX_HOURS", 24 * 7))
    # Newest messages read from one chat per report at most (busy chats: thousands a day).
    chat_max_messages: int = max(50, _int("CHAT_MAX_MESSAGES", 2000))
    # Messages shorter than this ("+", "lol", "да") are noise and never reach the AI.
    chat_min_chars: int = max(1, _int("CHAT_MIN_CHARS", 12))
    # How much of each message goes to the AI, and how many characters of messages go in one request.
    chat_message_chars: int = max(80, _int("CHAT_MESSAGE_CHARS", 300))
    chat_part_chars: int = max(2000, _int("CHAT_PART_CHARS", 10000))
    chat_max_tokens: int = max(1024, _int("CHAT_MAX_TOKENS", 4096))
    # Topics given to the final AI request at most: the hottest ones.
    chat_reduce_topics: int = max(5, _int("CHAT_REDUCE_TOPICS", 60))
    keep_chat_reports: int = max(1, _int("KEEP_CHAT_REPORTS", 30))

    # Watch page: search results given to the AI per item at most.
    watch_max_results: int = max(5, _int("WATCH_MAX_RESULTS", 20))
    # Key of tavily.com: web search besides Google News. Empty = Google News only, no key needed.
    tavily_api_key: str = _env("TAVILY_API_KEY")

    # Morning run (Mac agent, see mac/): not before this local time, once a day.
    morning_from: time = _time("MORNING_FROM", "07:00")
    # Called with POST when a morning run starts, so an app (e.g. Uvula) starts reading the progress file. Empty = off.
    progress_webhook_url: str = _env("PROGRESS_WEBHOOK_URL")

    # New model scout (settings → LM Studio): weekly look at Hugging Face for models that likely suit this Mac better.
    # Authors whose MLX models are looked at, comma-separated.
    model_scout_authors: tuple[str, ...] = _list("MODEL_SCOUT_AUTHORS", "lmstudio-community")
    # Largest model file size, GB: memory minus room for the system and the context (34 for a 48 GB Mac).
    model_scout_max_gb: float = _float("MODEL_SCOUT_MAX_GB", 34)
    # Quantization looked at (4 = the size and speed of the usual Q4 model).
    model_scout_bits: int = _int("MODEL_SCOUT_BITS", 4)
    # Speed: parameters working per token at most, billions (active ones for MoE, all for a dense model).
    model_scout_max_active_b: float = _float("MODEL_SCOUT_MAX_ACTIVE_B", 10)
    # Popularity: downloads in the last 30 days at least.
    model_scout_min_downloads: int = _int("MODEL_SCOUT_MIN_DOWNLOADS", 10000)
    model_scout_interval_days: int = max(1, _int("MODEL_SCOUT_INTERVAL_DAYS", 7))
    # How far back to look when the release date of the model in use is unknown.
    model_scout_lookback_days: int = max(1, _int("MODEL_SCOUT_LOOKBACK_DAYS", 180))

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"


settings = Settings()
