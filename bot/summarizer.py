from __future__ import annotations

import asyncio
import html
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

JsonPostFn = Callable[[str, dict[str, str], dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]]

# Deterministic static prefix improves Prompt Caching hit rate across all calls.
STATIC_SYSTEM_PREFIX = (
    "Ты — точный русскоязычный AI-ассистент для расшифровки голосовых сообщений, "
    "кружочков и рабочих Telegram-чатов.\n"
    "Общие правила:\n"
    "1. Отвечай строго на русском языке (сохраняй оригинальные имена, бренды, числа и даты).\n"
    "2. Ничего не выдумывай — опирайся только на переданную расшифровку или сообщения.\n"
    "3. Возвращай строго валидный JSON без пояснений вокруг него.\n"
)

MODE_INSTRUCTIONS: dict[str, str] = {
    "brief": (
        "Режим: краткая выжимка голосового сообщения.\n"
        'Формат JSON: {"title": string, "tldr": string, "bullets": [string], "action_items": [string], "deadlines": [string]}'
    ),
    "action": (
        "Режим: разбор созвона / постановки задач.\n"
        "Выдели принятые решения, конкретные задачи с ответственными и сроками, а также открытые вопросы.\n"
        'Формат JSON: {"title": string, "tldr": string, "bullets": [string], "action_items": [string], "deadlines": [string]}'
    ),
    "deep": (
        "Режим: глубокий аналитический разбор голосового сообщения или интервью.\n"
        "Зафиксируй скрытые риски, аргументы, договорённости, цифры и следующие шаги.\n"
        'Формат JSON: {"title": string, "tldr": string, "bullets": [string], "action_items": [string], "deadlines": [string]}'
    ),
    "digest": (
        "Режим: ежедневный дайджест группового Telegram-чата.\n"
        "Сгруппируй ключевые темы обсуждения, принятые решения, задачи с упоминанием авторов и нерешённые вопросы.\n"
        'Формат JSON: {"title": string, "tldr": string, "bullets": [string], "action_items": [string], "deadlines": [string]}'
    ),
}


@dataclass(frozen=True)
class StructuredSummary:
    title: str
    tldr: str
    bullets: tuple[str, ...] = field(default_factory=tuple)
    action_items: tuple[str, ...] = field(default_factory=tuple)
    deadlines: tuple[str, ...] = field(default_factory=tuple)
    model_used: str = ""

    def to_telegram_html(self) -> str:
        lines: list[str] = []
        if self.title:
            lines.append(f"<b>{html.escape(self.title)}</b>")
        if self.tldr:
            lines.append(f"\n<b>Суть:</b> {html.escape(self.tldr)}")
        if self.bullets:
            lines.append("\n<b>Главное:</b>")
            for item in self.bullets:
                lines.append(f"• {html.escape(item)}")
        if self.action_items:
            lines.append("\n<b>Задачи и шаги:</b>")
            for item in self.action_items:
                lines.append(f"☐ {html.escape(item)}")
        if self.deadlines:
            lines.append("\n<b>Сроки и цифры:</b>")
            for item in self.deadlines:
                lines.append(f"⏰ {html.escape(item)}")
        if self.model_used:
            lines.append(f"\n<i>Модель: {html.escape(self.model_used)}</i>")
        return "\n".join(lines).strip()


def build_system_prompt(mode: str) -> str:
    """Return a prompt with a stable static prefix followed by mode-specific schema."""
    normalized = mode if mode in MODE_INSTRUCTIONS else "brief"
    return f"{STATIC_SYSTEM_PREFIX}\n{MODE_INSTRUCTIONS[normalized]}"


def chunk_text(text: str, *, max_chars: int = 6000, overlap: int = 250) -> list[str]:
    """Split long transcripts cleanly along paragraph/sentence boundaries."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    total = len(cleaned)
    safe_overlap = max(0, min(overlap, max_chars // 4))

    while start < total:
        end = min(total, start + max_chars)
        if end < total:
            # Prefer splitting on paragraph or sentence break inside the trailing 30%
            search_from = start + int((end - start) * 0.7)
            split_pos = -1
            for sep in ("\n\n", "\n", ". ", "! ", "? "):
                idx = cleaned.rfind(sep, search_from, end)
                if idx != -1:
                    split_pos = idx + len(sep)
                    break
            if split_pos != -1 and split_pos > start:
                end = split_pos

        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= total:
            break
        start = max(start + 1, end - safe_overlap)

    return chunks


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", stripped, flags=re.IGNORECASE)
    candidate = fence.group(1).strip() if fence else stripped
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        first = candidate.find("{")
        last = candidate.rfind("}")
        if first != -1 and last > first:
            try:
                parsed = json.loads(candidate[first : last + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _as_clean_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    out = [str(item).strip() for item in value if str(item).strip()]
    return tuple(out)


def parse_summary_output(raw_text: str, *, default_title: str = "Сводка", model_used: str = "") -> StructuredSummary:
    """Parse JSON summary output, with resilient fallback for plain markdown bullet lists."""
    parsed = _extract_json_object(raw_text)
    if parsed is not None:
        return StructuredSummary(
            title=str(parsed.get("title") or default_title).strip(),
            tldr=str(parsed.get("tldr") or "").strip(),
            bullets=_as_clean_tuple(parsed.get("bullets")),
            action_items=_as_clean_tuple(parsed.get("action_items")),
            deadlines=_as_clean_tuple(parsed.get("deadlines")),
            model_used=model_used,
        )

    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    bullets: list[str] = []
    paragraphs: list[str] = []
    for line in lines:
        if re.match(r"^[-*•]\s+", line):
            bullets.append(re.sub(r"^[-*•]\s+", "", line).strip())
        else:
            paragraphs.append(line.lstrip("# ").strip())

    tldr = paragraphs[0] if paragraphs else raw_text.strip()[:300]
    return StructuredSummary(
        title=default_title,
        tldr=tldr,
        bullets=tuple(bullets),
        model_used=model_used,
    )


async def _default_json_post(
    url: str, headers: dict[str, str], payload: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    try:
        import httpx  # type: ignore
    except ImportError:
        httpx = None

    if httpx is not None:
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            try:
                data = resp.json()
            except ValueError:
                data = {"error": resp.text}
            return resp.status_code, data

    def _sync_call() -> tuple[int, dict[str, Any]]:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"error": raw}

    return await asyncio.to_thread(_sync_call)


class SummaryClient:
    """Routes summarization across DeepSeek V4.1 Flash / Gemini 4 Hydrogen and Claude Sonnet 5.6."""

    def __init__(
        self,
        *,
        base_url: str,
        anthropic_url: str,
        api_key: str,
        summary_model: str = "deepseek-v4-1-flash",
        fast_model: str = "gemini-4-hydrogen",
        deep_model: str = "claude-sonnet-5-6",
        http_post: JsonPostFn | None = None,
    ) -> None:
        self.chat_url = f"{base_url.rstrip('/')}/chat/completions"
        self.anthropic_url = anthropic_url
        self.api_key = api_key
        self.summary_model = summary_model
        self.fast_model = fast_model
        self.deep_model = deep_model
        self._http_post = http_post or _default_json_post

    async def _call_openai(self, *, model: str, system_prompt: str, user_text: str) -> str:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 900,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text},
            ],
        }
        status, data = await self._http_post(self.chat_url, headers, payload)
        if status < 200 or status >= 300:
            raise RuntimeError(f"Summary LLM ({model}) failed ({status}): {data}")
        return str(data["choices"][0]["message"]["content"])

    async def _call_anthropic(self, *, model: str, system_prompt: str, user_text: str) -> str:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        payload = {
            "model": model,
            "max_tokens": 1100,
            "temperature": 0.2,
            "system": [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": user_text}],
        }
        status, data = await self._http_post(self.anthropic_url, headers, payload)
        if status < 200 or status >= 300:
            raise RuntimeError(f"Anthropic LLM ({model}) failed ({status}): {data}")
        blocks = data.get("content") or []
        return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()

    async def _complete(self, *, model: str, system_prompt: str, user_text: str) -> str:
        if model.startswith("claude-"):
            return await self._call_anthropic(model=model, system_prompt=system_prompt, user_text=user_text)
        return await self._call_openai(model=model, system_prompt=system_prompt, user_text=user_text)

    async def summarize_transcript(
        self,
        transcript: str,
        *,
        mode: str = "brief",
        model_override: str | None = None,
        max_chars_per_chunk: int = 6000,
    ) -> StructuredSummary:
        chunks = chunk_text(transcript, max_chars=max_chars_per_chunk)
        if not chunks:
            return StructuredSummary(title="Пустое сообщение", tldr="Речь не распознана.")

        if model_override:
            target_model = model_override
        elif mode == "deep":
            target_model = self.deep_model
        else:
            target_model = self.summary_model

        system_prompt = build_system_prompt(mode)

        if len(chunks) == 1:
            raw = await self._complete(
                model=target_model,
                system_prompt=system_prompt,
                user_text=f"Расшифровка аудио:\n{chunks[0]}",
            )
            return parse_summary_output(raw, default_title="Краткая выжимка", model_used=target_model)

        # Map-reduce for long meetings: compress chunks with cheap fast_model, merge with target_model
        partials: list[str] = []
        chunk_prompt = build_system_prompt("brief")
        for idx, chunk in enumerate(chunks, start=1):
            part_raw = await self._complete(
                model=self.fast_model,
                system_prompt=chunk_prompt,
                user_text=f"Фрагмент {idx}/{len(chunks)} длинной аудиозаписи:\n{chunk}",
            )
            partials.append(f"--- Часть {idx} ---\n{part_raw}")

        merged_raw = await self._complete(
            model=target_model,
            system_prompt=system_prompt,
            user_text="Объедини промежуточные сводки в один целостный отчёт:\n" + "\n".join(partials),
        )
        return parse_summary_output(merged_raw, default_title="Итоги записи", model_used=target_model)

    async def summarize_digest(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        chat_title: str = "Групповой чат",
        model_override: str | None = None,
    ) -> StructuredSummary:
        if not messages:
            return StructuredSummary(
                title=f"Дайджест: {chat_title}",
                tldr="За выбранный период новых сообщений не было.",
            )

        lines = []
        for msg in messages:
            author = msg.get("author_name") or "Участник"
            prefix = "[голосовое] " if msg.get("is_voice") else ""
            lines.append(f"{author}: {prefix}{msg.get('text', '').strip()}")

        transcript = "\n".join(lines)
        target_model = model_override or self.summary_model
        chunks = chunk_text(transcript, max_chars=7000)
        system_prompt = build_system_prompt("digest")

        if len(chunks) == 1:
            raw = await self._complete(
                model=target_model,
                system_prompt=system_prompt,
                user_text=f"Сообщения чата «{chat_title}»:\n{chunks[0]}",
            )
            return parse_summary_output(raw, default_title=f"Дайджест: {chat_title}", model_used=target_model)

        partials = []
        for idx, chunk in enumerate(chunks, start=1):
            part = await self._complete(
                model=self.fast_model,
                system_prompt=system_prompt,
                user_text=f"Часть {idx}/{len(chunks)} сообщений чата «{chat_title}»:\n{chunk}",
            )
            partials.append(part)

        merged = await self._complete(
            model=target_model,
            system_prompt=system_prompt,
            user_text=f"Собери итоговый дайджест чата «{chat_title}» из частей:\n" + "\n".join(partials),
        )
        return parse_summary_output(merged, default_title=f"Дайджест: {chat_title}", model_used=target_model)
