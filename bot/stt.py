from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

HttpPostFn = Callable[[str, dict[str, str], bytes], Awaitable[tuple[int, bytes]]]


class STTError(RuntimeError):
    """Raised when Whisper-compatible speech-to-text fails."""


@dataclass(frozen=True)
class TranscriptResult:
    text: str
    language: str | None = None
    duration_seconds: float | None = None


def build_multipart_audio(
    *,
    filename: str,
    audio_bytes: bytes,
    model: str,
    language: str = "ru",
    content_type: str = "audio/ogg",
    boundary: str | None = None,
) -> tuple[bytes, str]:
    """Encode a Whisper `/v1/audio/transcriptions` multipart/form-data body using stdlib only."""
    token = boundary or f"modelseed-{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(
            f"--{token}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )

    add_field("model", model)
    if language:
        add_field("language", language)
    add_field("response_format", "verbose_json")

    safe_name = filename.replace('"', "")
    parts.append(
        f"--{token}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        + audio_bytes
        + b"\r\n"
    )
    parts.append(f"--{token}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={token}"


async def _default_http_post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
    try:
        import httpx  # type: ignore
    except ImportError:
        httpx = None

    if httpx is not None:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, headers=headers, content=body)
            return resp.status_code, resp.content

    def _sync_call() -> tuple[int, bytes]:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    return await asyncio.to_thread(_sync_call)


class WhisperSTTClient:
    """Async client for OpenAI-compatible Whisper STT or self-hosted faster-whisper server."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        model: str = "whisper-1",
        language: str = "ru",
        http_post: HttpPostFn | None = None,
    ) -> None:
        self.endpoint = f"{base_url.rstrip('/')}/audio/transcriptions"
        self.api_key = api_key
        self.model = model
        self.language = language
        self._http_post = http_post or _default_http_post

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "voice.ogg",
        content_type: str = "audio/ogg",
    ) -> TranscriptResult:
        if not audio_bytes:
            raise STTError("Empty audio payload")

        body, multipart_header = build_multipart_audio(
            filename=filename,
            audio_bytes=audio_bytes,
            model=self.model,
            language=self.language,
            content_type=content_type,
        )
        headers: dict[str, str] = {"Content-Type": multipart_header}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        status, raw = await self._http_post(self.endpoint, headers, body)
        if status < 200 or status >= 300:
            snippet = raw.decode("utf-8", errors="replace")[:240]
            raise STTError(f"STT request failed ({status}): {snippet}")

        payload: dict[str, Any]
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            # Some local faster-whisper servers return plain text when response_format is ignored
            return TranscriptResult(text=raw.decode("utf-8", errors="replace").strip())

        text = str(payload.get("text") or "").strip()
        duration = payload.get("duration")
        return TranscriptResult(
            text=text,
            language=payload.get("language") or self.language,
            duration_seconds=float(duration) if duration is not None else None,
        )
