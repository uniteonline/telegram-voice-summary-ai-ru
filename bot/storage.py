from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any


class DigestStorage:
    """Lightweight SQLite message buffer for `/digest`, per-chat mode, opt-out privacy, and stats."""

    def __init__(self, db_path: str = ":memory:") -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    author_name TEXT NOT NULL,
                    text TEXT NOT NULL,
                    is_voice INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_chat_messages_chat_time
                ON chat_messages (chat_id, created_at);

                CREATE TABLE IF NOT EXISTS chat_settings (
                    chat_id INTEGER PRIMARY KEY,
                    mode TEXT NOT NULL DEFAULT 'brief',
                    opt_out INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS usage_stats (
                    chat_id INTEGER PRIMARY KEY,
                    voice_count INTEGER NOT NULL DEFAULT 0,
                    audio_seconds INTEGER NOT NULL DEFAULT 0,
                    digest_count INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def close(self) -> None:
        self._conn.close()

    def get_chat_settings(self, chat_id: int, default_mode: str = "brief") -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT mode, opt_out FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return {"mode": default_mode, "opt_out": False}
        return {"mode": str(row["mode"]), "opt_out": bool(row["opt_out"])}

    def set_chat_mode(self, chat_id: int, mode: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO chat_settings (chat_id, mode, opt_out)
                VALUES (?, ?, 0)
                ON CONFLICT(chat_id) DO UPDATE SET mode = excluded.mode
                """,
                (chat_id, mode),
            )

    def set_opt_out(self, chat_id: int, opt_out: bool) -> int:
        """Toggle message buffering opt-out. When enabled, purges previously buffered chat messages."""
        purged = 0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO chat_settings (chat_id, mode, opt_out)
                VALUES (?, 'brief', ?)
                ON CONFLICT(chat_id) DO UPDATE SET opt_out = excluded.opt_out
                """,
                (chat_id, 1 if opt_out else 0),
            )
            if opt_out:
                cur = self._conn.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
                purged = cur.rowcount
        return purged

    def save_message(
        self,
        *,
        chat_id: int,
        user_id: int,
        author_name: str,
        text: str,
        is_voice: bool = False,
        created_at: int | None = None,
    ) -> bool:
        if not text.strip():
            return False
        settings = self.get_chat_settings(chat_id)
        if settings["opt_out"]:
            return False

        ts = int(time.time()) if created_at is None else int(created_at)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO chat_messages (chat_id, user_id, author_name, text, is_voice, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, user_id, author_name or "Участник", text.strip(), 1 if is_voice else 0, ts),
            )
        return True

    def get_recent_messages(
        self,
        chat_id: int,
        *,
        since_hours: int = 24,
        limit: int = 300,
        now_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        now = int(time.time()) if now_ts is None else int(now_ts)
        cutoff = now - max(1, since_hours) * 3600
        rows = self._conn.execute(
            """
            SELECT user_id, author_name, text, is_voice, created_at
            FROM chat_messages
            WHERE chat_id = ? AND created_at >= ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (chat_id, cutoff, limit),
        ).fetchall()
        return [
            {
                "user_id": int(r["user_id"]),
                "author_name": str(r["author_name"]),
                "text": str(r["text"]),
                "is_voice": bool(r["is_voice"]),
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]

    def cleanup_expired(self, *, ttl_hours: int = 48, now_ts: int | None = None) -> int:
        now = int(time.time()) if now_ts is None else int(now_ts)
        cutoff = now - max(1, ttl_hours) * 3600
        with self._conn:
            cur = self._conn.execute("DELETE FROM chat_messages WHERE created_at < ?", (cutoff,))
            return cur.rowcount

    def record_voice(self, chat_id: int, duration_seconds: int) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO usage_stats (chat_id, voice_count, audio_seconds, digest_count)
                VALUES (?, 1, ?, 0)
                ON CONFLICT(chat_id) DO UPDATE SET
                    voice_count = voice_count + 1,
                    audio_seconds = audio_seconds + excluded.audio_seconds
                """,
                (chat_id, max(0, int(duration_seconds))),
            )

    def record_digest(self, chat_id: int) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO usage_stats (chat_id, voice_count, audio_seconds, digest_count)
                VALUES (?, 0, 0, 1)
                ON CONFLICT(chat_id) DO UPDATE SET digest_count = digest_count + 1
                """,
                (chat_id,),
            )

    def get_stats(self, chat_id: int) -> dict[str, int]:
        row = self._conn.execute(
            "SELECT voice_count, audio_seconds, digest_count FROM usage_stats WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return {"voice_count": 0, "audio_seconds": 0, "digest_count": 0}
        return {
            "voice_count": int(row["voice_count"]),
            "audio_seconds": int(row["audio_seconds"]),
            "digest_count": int(row["digest_count"]),
        }
