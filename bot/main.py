from __future__ import annotations

import asyncio
import io
import logging
from typing import Any

from bot.config import VALID_MODES, BotConfig, load_config
from bot.storage import DigestStorage
from bot.stt import WhisperSTTClient
from bot.summarizer import SummaryClient

logger = logging.getLogger("telegram-voice-summary-ai-ru")


def format_duration(seconds: int) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    if mins >= 60:
        hours, rem_mins = divmod(mins, 60)
        return f"{hours} ч {rem_mins} мин"
    if mins > 0:
        return f"{mins} мин {secs} сек"
    return f"{secs} сек"


def build_bot_router(
    *,
    config: BotConfig,
    storage: DigestStorage,
    stt_client: WhisperSTTClient,
    summary_client: SummaryClient,
) -> Any:
    """Create an aiogram 3 Router wired to voice/video_note/audio + /start, /mode, /digest, /stats."""
    from aiogram import Bot, F, Router
    from aiogram.enums import ChatType, ParseMode
    from aiogram.filters import Command, CommandStart
    from aiogram.types import Message

    router = Router(name="voice_summary")

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        await message.answer(
            "Привет! Я расшифровываю <b>голосовые сообщения</b>, <b>кружочки</b> и аудио, "
            "а в групповых чатах умею собирать ежедневный <b>/digest</b>.\n\n"
            "Команды:\n"
            "• <code>/mode brief</code> — краткая выжимка (DeepSeek V4.1 Flash)\n"
            "• <code>/mode action</code> — чек-лист задач и решений\n"
            "• <code>/mode deep</code> — глубокий разбор (Claude Sonnet 5.6)\n"
            "• <code>/digest [часы]</code> — сводка чата за последние N часов (по умолчанию 24)\n"
            "• <code>/optout</code> / <code>/optin</code> — отключить или включить буфер сообщений для дайджеста\n"
            "• <code>/stats</code> — статистика сэкономленного времени",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("mode"))
    async def cmd_mode(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or parts[1].strip().lower() not in VALID_MODES:
            current = storage.get_chat_settings(message.chat.id, config.default_mode)["mode"]
            await message.answer(
                f"Текущий режим: <b>{current}</b>\n"
                "Доступные режимы: <code>brief</code>, <code>action</code>, <code>deep</code>.",
                parse_mode=ParseMode.HTML,
            )
            return
        new_mode = parts[1].strip().lower()
        storage.set_chat_mode(message.chat.id, new_mode)
        await message.answer(f"Режим суммаризации переключён на <b>{new_mode}</b>.", parse_mode=ParseMode.HTML)

    @router.message(Command("optout"))
    async def cmd_optout(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        purged = storage.set_opt_out(message.chat.id, True)
        await message.answer(
            f"Буферизация сообщений для /digest отключена. Удалено сохранённых записей: {purged}."
        )

    @router.message(Command("optin"))
    async def cmd_optin(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        storage.set_opt_out(message.chat.id, False)
        await message.answer("Буферизация сообщений для /digest снова включена.")

    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        stats = storage.get_stats(message.chat.id)
        settings = storage.get_chat_settings(message.chat.id, config.default_mode)
        await message.answer(
            f"<b>Статистика чата</b>\n"
            f"• Обработано аудио/кружочков: {stats['voice_count']}\n"
            f"• Суммарная длительность: {format_duration(stats['audio_seconds'])}\n"
            f"• Собрано дайджестов: {stats['digest_count']}\n"
            f"• Текущий режим: <code>{settings['mode']}</code>\n"
            f"• Модель по умолчанию: <code>{config.summary_model}</code>",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("digest"))
    async def cmd_digest(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        parts = (message.text or "").split(maxsplit=1)
        hours = 24
        if len(parts) == 2 and parts[1].strip().isdigit():
            hours = max(1, min(168, int(parts[1].strip())))

        storage.cleanup_expired(ttl_hours=config.digest_ttl_hours)
        recent = storage.get_recent_messages(message.chat.id, since_hours=hours)
        if not recent:
            await message.answer(f"За последние {hours} ч в буфере нет сообщений для дайджеста.")
            return

        status_msg = await message.answer(f"Собираю дайджест по {len(recent)} сообщениям за {hours} ч...")
        summary = await summary_client.summarize_digest(
            recent,
            chat_title=message.chat.title or "Чат",
        )
        storage.record_digest(message.chat.id)
        await status_msg.edit_text(summary.to_telegram_html(), parse_mode=ParseMode.HTML)

    @router.message(F.voice | F.video_note | F.audio)
    async def handle_audio_media(message: Message, bot: Bot) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return

        if message.voice is not None:
            file_id = message.voice.file_id
            duration = int(message.voice.duration or 0)
            filename = "voice.ogg"
            content_type = message.voice.mime_type or "audio/ogg"
        elif message.video_note is not None:
            file_id = message.video_note.file_id
            duration = int(message.video_note.duration or 0)
            filename = "video_note.mp4"
            content_type = "video/mp4"
        elif message.audio is not None:
            file_id = message.audio.file_id
            duration = int(message.audio.duration or 0)
            filename = message.audio.file_name or "audio.mp3"
            content_type = message.audio.mime_type or "audio/mpeg"
        else:
            return

        if duration > config.max_audio_seconds:
            await message.reply(
                f"Аудио слишком длинное ({format_duration(duration)}). "
                f"Максимум: {format_duration(config.max_audio_seconds)}."
            )
            return

        placeholder = await message.reply("Расшифровываю и делаю выжимку...")
        buffer = io.BytesIO()
        await bot.download(file_id, destination=buffer)

        transcript = await stt_client.transcribe(
            buffer.getvalue(),
            filename=filename,
            content_type=content_type,
        )
        if not transcript.text:
            await placeholder.edit_text("Не удалось распознать речь в сообщении.")
            return

        author = (message.from_user.full_name if message.from_user else None) or "Участник"
        user_id = message.from_user.id if message.from_user else 0
        if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
            storage.save_message(
                chat_id=message.chat.id,
                user_id=user_id,
                author_name=author,
                text=transcript.text,
                is_voice=True,
            )

        mode = storage.get_chat_settings(message.chat.id, config.default_mode)["mode"]
        summary = await summary_client.summarize_transcript(transcript.text, mode=mode)
        storage.record_voice(message.chat.id, duration)
        await placeholder.edit_text(summary.to_telegram_html(), parse_mode=ParseMode.HTML)

    @router.message(F.text)
    async def buffer_group_text(message: Message) -> None:
        if not config.is_chat_allowed(message.chat.id):
            return
        if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
            return
        text = (message.text or "").strip()
        if not text or text.startswith("/"):
            return
        author = (message.from_user.full_name if message.from_user else None) or "Участник"
        user_id = message.from_user.id if message.from_user else 0
        storage.save_message(
            chat_id=message.chat.id,
            user_id=user_id,
            author_name=author,
            text=text,
            is_voice=False,
        )

    return router


async def run_bot() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    config = load_config()
    if not config.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")
    if not config.modelseed_api_key:
        raise RuntimeError("MODELSEED_API_KEY is required")

    from aiogram import Bot, Dispatcher

    storage = DigestStorage(config.sqlite_path)
    stt_client = WhisperSTTClient(
        base_url=config.stt_base_url,
        api_key=config.stt_api_key,
        model=config.stt_model,
        language=config.stt_language,
    )
    summary_client = SummaryClient(
        base_url=config.modelseed_base_url,
        anthropic_url=config.modelseed_anthropic_url,
        api_key=config.modelseed_api_key,
        summary_model=config.summary_model,
        fast_model=config.fast_model,
        deep_model=config.deep_model,
    )

    dp = Dispatcher()
    dp.include_router(
        build_bot_router(
            config=config,
            storage=storage,
            stt_client=stt_client,
            summary_client=summary_client,
        )
    )

    bot = Bot(token=config.telegram_bot_token)
    logger.info(
        "Starting bot | base_url=%s | summary=%s | deep=%s",
        config.modelseed_base_url,
        config.summary_model,
        config.deep_model,
    )
    try:
        await dp.start_polling(bot)
    finally:
        storage.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_bot())
