# telegram-voice-summary-ai-ru — ИИ-бот Телеграм для расшифровки голосовых и дайджестов (MIT)

> 🎙️ **Новинка (MIT):** [`ru-open-skydive`](https://github.com/uniteonline/ru-open-skydive) — открытый русскоязычный голосовой ИИ-агент для Windows (аналог OpenAI Skydive, DeepSeek V4.1 + Claude 5.6, защита банков РФ и Госуслуг) · [Разбор и запуск за 60 сек →](https://modelseed.dev/blog/openai-skydive-analog-na-russkom-golosovoe-upravlenie-pk/?utm_source=github&utm_medium=sibling_repo&utm_campaign=ru-open-skydive)


> **Modelseed AI Agents & Messengers Suite:** [Все 4 открытых MIT-шаблона ИИ-агентов → modelseed.dev/messengers/](https://modelseed.dev/messengers/) · [Создание ИИ-агента и ИИ-бота в Telegram (Блог) →](https://modelseed.dev/blog/whatsapp-telegram-ai-bot-v-rossii-2026/) · [Получить и пополнить DeepSeek API ключ (СБП) →](https://modelseed.dev/docs/deepseek-api-key/)

Открытый **ИИ-бот Телеграм на Python (`aiogram 3`)** для русскоязычных личных и рабочих чатов: **расшифровка голосовых сообщений в Telegram (`voice`)**, видео-кружочков (`video_note`) и длинных созвонов в краткие тезисы и задачи, плюс ежедневный **дайджест группового чата (`/digest`)**.

Работает через единый [агрегатор API нейросетей без VPN Modelseed](https://modelseed.dev/docs/ai-api-gateway/) (эндпоинт РФ `https://ruapi.modelseed.dev/v1` для **DeepSeek 4.1 API**, **Claude API** и **Gemini 4 в России** без VPN; для Казахстана и зарубежных VPS — `https://api.modelseed.dev/v1`).

---

## Возможности

- **Голосовые, кружочки и длинные аудио** (до 15 минут по умолчанию): Whisper-совместимая транскрибация (облачный `/v1/audio/transcriptions` или локальный `faster-whisper` в Docker Compose).
- **Три режима суммаризации (`/mode`)**:
  - `brief` — быстрая выжимка (суть + буллиты + сроки) на `deepseek-v4-1-flash`
  - `action` — чек-лист решений, ответственных и дедлайнов
  - `deep` — глубокий разбор сложных созвонов и интервью на `claude-sonnet-5-6` (с Anthropic Prompt Caching)
- **Автоматический чанкинг длинных записей**: map-reduce через быстрый `gemini-4-hydrogen` для фрагментов + финальная сборка.
- **Групповой `/digest` на SQLite**: буфер сообщений с автоочисткой по TTL (`DIGEST_TTL_HOURS=48`) и приватным переключателем `/optout` (полностью удаляет историю чата и отключает запись).
- **Unit-тесты без установки зависимостей**: `python -m unittest discover -s tests` проходит на чистом Python 3.10+ stdlib.

---

## Команды бота

| Команда | Описание |
| --- | --- |
| `/start` | Краткая справка по командам и режимам |
| `/mode brief \| action \| deep` | Переключить стиль выжимки для текущего чата |
| `/digest [часы]` | Сделать сводку переписки в группе за последние N часов (по умолчанию 24) |
| `/optout` / `/optin` | Выключить (с очисткой буфера) или включить запись сообщений для `/digest` |
| `/stats` | Сколько голосовых расшифровано и сколько минут сэкономлено |

---

## Быстрый старт

### 1. Подготовьте ключи

1. Создайте бота в `@BotFather` и получите `TELEGRAM_BOT_TOKEN`.
2. Выпустите ключ API по инструкции [DeepSeek API Key на Modelseed](https://modelseed.dev/docs/deepseek-api-key/) (поддерживает единый [OpenAI SDK](https://modelseed.dev/docs/openai-sdk/) и все модели линейки [DeepSeek](https://modelseed.dev/models/deepseek/)).

### 2. Запустите локально или в Docker

```bash
git clone https://github.com/uniteonline/telegram-voice-summary-ai-ru.git
cd telegram-voice-summary-ai-ru
cp .env.example .env

# Прогнать тесты (без pip install)
python -m unittest discover -s tests -v

# Запуск через Docker Compose
docker compose up -d --build

# Опционально: с локальным faster-whisper (укажите STT_BASE_URL=http://faster-whisper:8000/v1)
docker compose --profile local-stt up -d --build
```

Или без Docker:

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m bot.main
```

---

## Ориентировочная стоимость суммаризации

Указаны ориентиры для типовой нагрузки на 100 голосовых (по ~1 мин, ~180 слов) и 30 групповых дайджестов в месяц; точные тарифы смотрите в [прайс-листе Modelseed](https://modelseed.dev/pricing/):

| Сценарий | Модель | Средний объём токенов | Зачем выбирать |
| --- | --- | --- | --- |
| Короткие голосовые (`brief` / `action`) | `deepseek-v4-1-flash` | ~600 in / ~200 out | Минимальная цена за 100+ голосовых в день, стабильный JSON |
| Промежуточный чанкинг длинных записей | `gemini-4-hydrogen` | ~2 000 in / ~300 out | Быстрое сжатие 10–30-минутных совещаний |
| Глубокий разбор (`deep`) | `claude-sonnet-5-6` | ~1 500 in / ~500 out (с кэшем промпта) | Лучшая структура для переговоров, рисков и интервью |

> Фиксированный системный префикс (`STATIC_SYSTEM_PREFIX`) в `bot/summarizer.py` сохраняет стабильное начало промпта, повышая долю попаданий в Prompt Caching.

---

## English Summary

`telegram-voice-summary-ai-ru` is a clean Python (`aiogram 3`) Telegram bot for transcribing Russian/CIS voice notes, video circles (`video_note`), and audio files via Whisper-compatible STT (cloud or self-hosted `faster-whisper`) and generating structured summaries, action checklists, and daily group chat `/digest` reports. It uses `deepseek-v4-1-flash` / `gemini-4-hydrogen` via Modelseed's OpenAI-compatible gateway (`https://ruapi.modelseed.dev/v1`) with an optional `claude-sonnet-5-6` deep-analysis mode (`/v1/messages` + Prompt Caching) and an opt-out-friendly SQLite buffer with TTL cleanup.

```bash
python -m unittest discover -s tests -v
```

## License

MIT — Copyright (c) 2026 Modelseed
