from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

VALID_MODES = frozenset({"brief", "action", "deep"})


def _parse_chat_ids(raw: str) -> frozenset[int]:
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        result.add(int(cleaned))
    return frozenset(result)


def _derive_anthropic_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/v1"):
        return f"{trimmed}/messages"
    return f"{trimmed}/v1/messages"


@dataclass(frozen=True)
class BotConfig:
    telegram_bot_token: str
    modelseed_api_key: str
    modelseed_base_url: str = "https://ruapi.modelseed.dev/v1"
    modelseed_anthropic_url: str = "https://ruapi.modelseed.dev/v1/messages"
    summary_model: str = "deepseek-v4-1-flash"
    fast_model: str = "gemini-4-hydrogen"
    deep_model: str = "claude-sonnet-5-6"
    stt_base_url: str = "https://ruapi.modelseed.dev/v1"
    stt_api_key: str = ""
    stt_model: str = "whisper-1"
    stt_language: str = "ru"
    max_audio_seconds: int = 900
    allowed_chat_ids: frozenset[int] = frozenset()
    sqlite_path: str = "./data/digest.db"
    digest_ttl_hours: int = 48
    default_mode: str = "brief"

    def is_chat_allowed(self, chat_id: int) -> bool:
        if not self.allowed_chat_ids:
            return True
        return chat_id in self.allowed_chat_ids


def load_config(env: Mapping[str, str] | None = None) -> BotConfig:
    source = os.environ if env is None else env

    base_url = (source.get("MODELSEED_BASE_URL") or "https://ruapi.modelseed.dev/v1").rstrip("/")
    anthropic_url = (source.get("MODELSEED_ANTHROPIC_URL") or "").strip() or _derive_anthropic_url(base_url)
    api_key = (source.get("MODELSEED_API_KEY") or "").strip()
    stt_base_url = (source.get("STT_BASE_URL") or base_url).rstrip("/")
    stt_api_key = (source.get("STT_API_KEY") or "").strip() or api_key

    max_audio = int(source.get("MAX_AUDIO_SECONDS") or "900")
    if max_audio <= 0:
        raise ValueError("MAX_AUDIO_SECONDS must be positive")

    ttl_hours = int(source.get("DIGEST_TTL_HOURS") or "48")
    if ttl_hours <= 0:
        raise ValueError("DIGEST_TTL_HOURS must be positive")

    default_mode = (source.get("DEFAULT_MODE") or "brief").strip().lower()
    if default_mode not in VALID_MODES:
        default_mode = "brief"

    return BotConfig(
        telegram_bot_token=(source.get("TELEGRAM_BOT_TOKEN") or "").strip(),
        modelseed_api_key=api_key,
        modelseed_base_url=base_url,
        modelseed_anthropic_url=anthropic_url,
        summary_model=(source.get("SUMMARY_MODEL") or "deepseek-v4-1-flash").strip(),
        fast_model=(source.get("FAST_MODEL") or "gemini-4-hydrogen").strip(),
        deep_model=(source.get("DEEP_MODEL") or "claude-sonnet-5-6").strip(),
        stt_base_url=stt_base_url,
        stt_api_key=stt_api_key,
        stt_model=(source.get("STT_MODEL") or "whisper-1").strip(),
        stt_language=(source.get("STT_LANGUAGE") or "ru").strip(),
        max_audio_seconds=max_audio,
        allowed_chat_ids=_parse_chat_ids(source.get("ALLOWED_CHAT_IDS") or ""),
        sqlite_path=(source.get("SQLITE_PATH") or "./data/digest.db").strip(),
        digest_ttl_hours=ttl_hours,
        default_mode=default_mode,
    )
