from __future__ import annotations

import json
import unittest
from typing import Any

from bot.config import load_config
from bot.main import format_duration
from bot.storage import DigestStorage
from bot.stt import STTError, WhisperSTTClient, build_multipart_audio
from bot.summarizer import (
    STATIC_SYSTEM_PREFIX,
    SummaryClient,
    build_system_prompt,
    chunk_text,
    parse_summary_output,
)


class ConfigAndFormattingTests(unittest.TestCase):
    def test_load_config_defaults_and_allowlist(self) -> None:
        cfg = load_config(
            {
                "TELEGRAM_BOT_TOKEN": "123:ABC",
                "MODELSEED_API_KEY": "ms-key-1",
                "ALLOWED_CHAT_IDS": "1001, -100999888 ",
            }
        )
        self.assertEqual(cfg.modelseed_base_url, "https://ruapi.modelseed.dev/v1")
        self.assertEqual(cfg.modelseed_anthropic_url, "https://ruapi.modelseed.dev/v1/messages")
        self.assertEqual(cfg.summary_model, "deepseek-v4-1-flash")
        self.assertEqual(cfg.fast_model, "gemini-4-hydrogen")
        self.assertEqual(cfg.deep_model, "claude-sonnet-5-6")
        self.assertEqual(cfg.stt_api_key, "ms-key-1")
        self.assertTrue(cfg.is_chat_allowed(1001))
        self.assertTrue(cfg.is_chat_allowed(-100999888))
        self.assertFalse(cfg.is_chat_allowed(42))

    def test_load_config_validates_positive_limits(self) -> None:
        with self.assertRaises(ValueError):
            load_config({"MAX_AUDIO_SECONDS": "0"})
        with self.assertRaises(ValueError):
            load_config({"DIGEST_TTL_HOURS": "-5"})

    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(45), "45 сек")
        self.assertEqual(format_duration(125), "2 мин 5 сек")
        self.assertEqual(format_duration(3720), "1 ч 2 мин")


class SummarizerLogicTests(unittest.TestCase):
    def test_deterministic_system_prefix_for_prompt_caching(self) -> None:
        p_brief = build_system_prompt("brief")
        p_action = build_system_prompt("action")
        p_digest = build_system_prompt("digest")

        self.assertTrue(p_brief.startswith(STATIC_SYSTEM_PREFIX))
        self.assertTrue(p_action.startswith(STATIC_SYSTEM_PREFIX))
        self.assertTrue(p_digest.startswith(STATIC_SYSTEM_PREFIX))
        self.assertNotEqual(p_brief, p_action)

    def test_chunk_text_splits_long_transcript_on_boundaries(self) -> None:
        sentence = "Мы согласовали план релиза на вторник и проверили миграции. "
        long_text = sentence * 120  # > 7000 chars
        chunks = chunk_text(long_text, max_chars=2000, overlap=150)

        self.assertGreaterEqual(len(chunks), 4)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 2000)
        self.assertIn("план релиза", chunks[0])
        self.assertIn("проверили миграции", chunks[-1])

    def test_parse_summary_output_json_and_markdown_fallback(self) -> None:
        fenced_json = """```json
        {
          "title": "Созвон по интеграции",
          "tldr": "Договорились запустить пилот в пятницу.",
          "bullets": ["Выбран шлюз <Modelseed>", "Бюджет утверждён"],
          "action_items": ["Алексей — подготовить ключи"],
          "deadlines": ["Пятница 16:00 МСК"]
        }
        ```"""
        parsed = parse_summary_output(fenced_json, model_used="deepseek-v4-1-flash")
        self.assertEqual(parsed.title, "Созвон по интеграции")
        self.assertEqual(len(parsed.bullets), 2)
        self.assertEqual(parsed.action_items, ("Алексей — подготовить ключи",))
        html_out = parsed.to_telegram_html()
        self.assertIn("&lt;Modelseed&gt;", html_out)
        self.assertIn("deepseek-v4-1-flash", html_out)

        markdown_raw = "Краткий итог встречи\n- Обновили тарифы\n- Запустили тест"
        fallback = parse_summary_output(markdown_raw, default_title="Выжимка")
        self.assertEqual(fallback.tldr, "Краткий итог встречи")
        self.assertEqual(fallback.bullets, ("Обновили тарифы", "Запустили тест"))


class StorageTests(unittest.TestCase):
    def test_sqlite_digest_buffer_ttl_and_opt_out(self) -> None:
        store = DigestStorage(":memory:")
        try:
            now = 1_750_000_000
            # Expired message (72h ago)
            store.save_message(
                chat_id=-1001,
                user_id=10,
                author_name="Иван",
                text="Старое сообщение",
                created_at=now - 72 * 3600,
            )
            # Fresh messages
            store.save_message(
                chat_id=-1001,
                user_id=11,
                author_name="Анна",
                text="Надо обновить прайс до четверга",
                created_at=now - 3600,
            )
            store.save_message(
                chat_id=-1001,
                user_id=12,
                author_name="Олег",
                text="Согласен, беру задачу на себя",
                is_voice=True,
                created_at=now - 600,
            )

            removed = store.cleanup_expired(ttl_hours=48, now_ts=now)
            self.assertEqual(removed, 1)

            recent = store.get_recent_messages(-1001, since_hours=24, now_ts=now)
            self.assertEqual(len(recent), 2)
            self.assertEqual(recent[0]["author_name"], "Анна")
            self.assertTrue(recent[1]["is_voice"])

            # Mode & stats persistence
            store.set_chat_mode(-1001, "action")
            self.assertEqual(store.get_chat_settings(-1001)["mode"], "action")
            store.record_voice(-1001, 130)
            store.record_digest(-1001)
            stats = store.get_stats(-1001)
            self.assertEqual(stats, {"voice_count": 1, "audio_seconds": 130, "digest_count": 1})

            # Opt-out purges existing buffer and blocks future inserts
            purged = store.set_opt_out(-1001, True)
            self.assertEqual(purged, 2)
            saved = store.save_message(
                chat_id=-1001,
                user_id=11,
                author_name="Анна",
                text="Приватное сообщение",
                created_at=now,
            )
            self.assertFalse(saved)
            self.assertEqual(store.get_recent_messages(-1001, since_hours=24, now_ts=now), [])
        finally:
            store.close()


class AsyncPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_stt_and_summary_end_to_end_pipeline(self) -> None:
        stt_calls: list[dict[str, Any]] = []

        async def fake_stt_post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
            stt_calls.append({"url": url, "headers": headers, "body": body})
            resp = {
                "text": "Коллеги, переносим демо на четверг в 15:00. Марина подготовит презентацию.",
                "language": "ru",
                "duration": 22.5,
            }
            return 200, json.dumps(resp).encode("utf-8")

        llm_calls: list[dict[str, Any]] = []

        async def fake_llm_post(
            url: str, headers: dict[str, str], payload: dict[str, Any]
        ) -> tuple[int, dict[str, Any]]:
            llm_calls.append({"url": url, "headers": headers, "payload": payload})
            if url.endswith("/messages"):
                return 200, {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "title": "Глубокий разбор",
                                    "tldr": "Демо перенесено на четверг 15:00.",
                                    "bullets": ["Риск нехватки времени на ревью слайдов"],
                                    "action_items": ["Марина — подготовить презентацию"],
                                    "deadlines": ["Четверг 15:00"],
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ]
                }
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "title": "Перенос демо",
                                    "tldr": "Демо переносится на четверг 15:00.",
                                    "bullets": ["Марина отвечает за презентацию"],
                                    "action_items": ["Марина — сделать презентацию"],
                                    "deadlines": ["Четверг 15:00"],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        body, content_type = build_multipart_audio(
            filename="circle.mp4",
            audio_bytes=b"FAKE_AUDIO_BYTES",
            model="whisper-1",
            language="ru",
            content_type="video/mp4",
            boundary="testbound",
        )
        self.assertIn(b'name="model"\r\n\r\nwhisper-1', body)
        self.assertIn(b"FAKE_AUDIO_BYTES", body)
        self.assertEqual(content_type, "multipart/form-data; boundary=testbound")

        stt = WhisperSTTClient(
            base_url="https://ruapi.modelseed.dev/v1",
            api_key="ms-test-key",
            http_post=fake_stt_post,
        )
        transcript = await stt.transcribe(b"OGG_DATA", filename="voice.ogg")
        self.assertEqual(stt_calls[0]["url"], "https://ruapi.modelseed.dev/v1/audio/transcriptions")
        self.assertEqual(stt_calls[0]["headers"]["Authorization"], "Bearer ms-test-key")
        self.assertIn("Марина", transcript.text)

        summarizer = SummaryClient(
            base_url="https://ruapi.modelseed.dev/v1",
            anthropic_url="https://ruapi.modelseed.dev/v1/messages",
            api_key="ms-test-key",
            http_post=fake_llm_post,
        )

        # Standard mode -> DeepSeek V4.1 Flash via OpenAI endpoint
        brief = await summarizer.summarize_transcript(transcript.text, mode="brief")
        self.assertEqual(llm_calls[0]["url"], "https://ruapi.modelseed.dev/v1/chat/completions")
        self.assertEqual(llm_calls[0]["payload"]["model"], "deepseek-v4-1-flash")
        self.assertEqual(brief.title, "Перенос демо")

        # Deep mode -> Claude Sonnet 5.6 via Anthropic /v1/messages with Prompt Caching
        deep = await summarizer.summarize_transcript(transcript.text, mode="deep")
        self.assertEqual(llm_calls[1]["url"], "https://ruapi.modelseed.dev/v1/messages")
        self.assertEqual(llm_calls[1]["headers"]["x-api-key"], "ms-test-key")
        self.assertEqual(llm_calls[1]["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(llm_calls[1]["payload"]["model"], "claude-sonnet-5-6")
        self.assertEqual(llm_calls[1]["payload"]["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(deep.title, "Глубокий разбор")

        # Long transcript map-reduce uses fast_model (gemini-4-hydrogen) for chunks
        long_text = ("Обсудили архитектуру и план миграции на новый квартал. " * 30).strip()
        llm_calls.clear()
        merged = await summarizer.summarize_transcript(long_text, mode="action", max_chars_per_chunk=500)
        self.assertGreaterEqual(len(llm_calls), 3)
        self.assertEqual(llm_calls[0]["payload"]["model"], "gemini-4-hydrogen")
        self.assertEqual(llm_calls[-1]["payload"]["model"], "deepseek-v4-1-flash")
        self.assertEqual(merged.model_used, "deepseek-v4-1-flash")

        # Group /digest pipeline
        llm_calls.clear()
        digest = await summarizer.summarize_digest(
            [
                {"author_name": "Артём", "text": "Выкатили релиз 2.4", "is_voice": False},
                {"author_name": "Юля", "text": "Надо проверить алерты до 18:00", "is_voice": True},
            ],
            chat_title="Разработка",
        )
        self.assertEqual(len(llm_calls), 1)
        self.assertIn("[голосовое]", llm_calls[0]["payload"]["messages"][1]["content"])
        self.assertTrue(digest.tldr)

        # Empty audio guard
        with self.assertRaises(STTError):
            await stt.transcribe(b"")


if __name__ == "__main__":
    unittest.main()
