"""SQLite (local) or Postgres (Heroku) storage for settings, per-chat rules, drafts and reminders."""

import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chats (
    chat_id INTEGER PRIMARY KEY, mode TEXT, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent (
    chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (chat_id, msg_id));
"""


def open_db(target: Path | str) -> "DB":
    """mongodb:// URIs use MongoDB; postgres:// URLs or file paths use DB."""
    if str(target).startswith(("mongodb://", "mongodb+srv://")):
        from .mongo import MongoDB

        return MongoDB(str(target))  # type: ignore[return-value]
    return DB(target)


class DB:
    def __init__(self, path: Path | str) -> None:
        self.target = str(path)
        self.postgres = self.target.startswith(("postgres://", "postgresql://"))
        self.conn: Any = self._connect()
        schema = SCHEMA
        if self.postgres:
            # Telegram ids need 64 bits; Postgres REAL is too imprecise for timestamps.
            schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            schema = schema.replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION")
        for statement in filter(str.strip, schema.split(";")):
            self._run(statement)

    def _connect(self) -> Any:
        if self.postgres:
            import psycopg

            return psycopg.connect(self.target, autocommit=True)
        return sqlite3.connect(self.target, isolation_level=None)

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> tuple[list[Any], int]:
        """Run one statement; returns (rows, affected row count)."""
        if self.postgres:
            sql = sql.replace("?", "%s")
            if self.conn.closed or self.conn.broken:  # Heroku restarts databases for maintenance
                self.conn = self._connect()
        cur = self.conn.execute(sql, args)
        rows = cur.fetchall() if cur.description else []
        return rows, cur.rowcount

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Any:
        rows, _ = self._run(sql, args)
        return rows[0] if rows else None

    def get(self, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        return str(row[0]) if row else default

    def set(self, key: str, value: str) -> None:
        sql = "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        self._run(sql, (key, value))

    def chat_mode(self, chat_id: int) -> str | None:
        row = self._one("SELECT mode FROM chats WHERE chat_id=?", (chat_id,))
        return str(row[0]) if row and row[0] else None

    def set_chat_mode(self, chat_id: int, mode: str | None) -> None:
        self._run(
            "INSERT INTO chats (chat_id, mode) VALUES (?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET mode=excluded.mode",
            (chat_id, mode),
        )

    def chat_modes(self) -> list[tuple[int, str]]:
        return self._run("SELECT chat_id, mode FROM chats WHERE mode IS NOT NULL")[0]

    def note(self, chat_id: int) -> str:
        row = self._one("SELECT note FROM chats WHERE chat_id=?", (chat_id,))
        return str(row[0]) if row else ""

    def set_note(self, chat_id: int, note: str) -> None:
        self._run(
            "INSERT INTO chats (chat_id, note) VALUES (?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET note=excluded.note",
            (chat_id, note),
        )

    def add_draft(self, chat_id: int, text: str) -> int:
        sql = "INSERT INTO drafts (chat_id, text) VALUES (?,?) RETURNING id"
        return int(self._one(sql, (chat_id, text))[0])

    def draft(self, draft_id: int) -> tuple[int, str] | None:
        row: tuple[int, str] | None = self._one(
            "SELECT chat_id, text FROM drafts WHERE id=?", (draft_id,)
        )
        return row

    def drafts(self) -> list[tuple[int, int, str]]:
        return self._run("SELECT id, chat_id, text FROM drafts ORDER BY id")[0]

    def delete_draft(self, draft_id: int) -> bool:
        return self._run("DELETE FROM drafts WHERE id=?", (draft_id,))[1] > 0

    def clear_chat_drafts(self, chat_id: int) -> None:
        self._run("DELETE FROM drafts WHERE chat_id=?", (chat_id,))

    def add_reminder(self, due: float, text: str) -> int:
        sql = "INSERT INTO reminders (due, text) VALUES (?,?) RETURNING id"
        return int(self._one(sql, (due, text))[0])

    def reminders(self) -> list[tuple[int, float, str]]:
        return self._run("SELECT id, due, text FROM reminders ORDER BY due")[0]

    def delete_reminder(self, reminder_id: int) -> bool:
        return (
            self._run("DELETE FROM reminders WHERE id=?", (reminder_id,))[1] > 0
        )

    def record_sent(self, chat_id: int, msg_id: int) -> None:
        self._run(
            "INSERT INTO sent VALUES (?,?,?) ON CONFLICT DO NOTHING", (chat_id, msg_id, time.time())
        )

    def was_sent(self, chat_id: int, msg_id: int) -> bool:
        row = self._one("SELECT 1 FROM sent WHERE chat_id=? AND msg_id=?", (chat_id, msg_id))
        return row is not None

    def sent_count(self, since: float, chat_id: int | None = None) -> int:
        sql, args = "SELECT COUNT(*) FROM sent WHERE ts>=?", (since,)
        if chat_id is not None:
            sql, args = sql + " AND chat_id=?", (since, chat_id)
        return int(self._one(sql, args)[0])

    def delete_prefix(self, prefix: str) -> None:
        self._run("DELETE FROM settings WHERE key LIKE ?", (prefix + "%",))
