"""SQLite storage for settings, per-chat rules, drafts and reminders."""

import sqlite3
import time
from pathlib import Path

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


class DB:
    def __init__(self, path: Path | str) -> None:
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def get(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else default

    def set(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def chat_mode(self, chat_id: int) -> str | None:
        row = self.conn.execute("SELECT mode FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return str(row[0]) if row and row[0] else None

    def set_chat_mode(self, chat_id: int, mode: str | None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO chats (chat_id, mode) VALUES (?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET mode=excluded.mode",
                (chat_id, mode),
            )

    def chat_modes(self) -> list[tuple[int, str]]:
        return self.conn.execute("SELECT chat_id, mode FROM chats WHERE mode IS NOT NULL").fetchall()

    def note(self, chat_id: int) -> str:
        row = self.conn.execute("SELECT note FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return str(row[0]) if row else ""

    def set_note(self, chat_id: int, note: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO chats (chat_id, note) VALUES (?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET note=excluded.note",
                (chat_id, note),
            )

    def add_draft(self, chat_id: int, text: str) -> int:
        with self.conn:
            cur = self.conn.execute("INSERT INTO drafts (chat_id, text) VALUES (?,?)", (chat_id, text))
        assert cur.lastrowid is not None
        return cur.lastrowid

    def draft(self, draft_id: int) -> tuple[int, str] | None:
        row: tuple[int, str] | None = self.conn.execute(
            "SELECT chat_id, text FROM drafts WHERE id=?", (draft_id,)
        ).fetchone()
        return row

    def drafts(self) -> list[tuple[int, int, str]]:
        return self.conn.execute("SELECT id, chat_id, text FROM drafts ORDER BY id").fetchall()

    def delete_draft(self, draft_id: int) -> bool:
        with self.conn:
            return self.conn.execute("DELETE FROM drafts WHERE id=?", (draft_id,)).rowcount > 0

    def clear_chat_drafts(self, chat_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM drafts WHERE chat_id=?", (chat_id,))

    def add_reminder(self, due: float, text: str) -> int:
        with self.conn:
            cur = self.conn.execute("INSERT INTO reminders (due, text) VALUES (?,?)", (due, text))
        assert cur.lastrowid is not None
        return cur.lastrowid

    def reminders(self) -> list[tuple[int, float, str]]:
        return self.conn.execute("SELECT id, due, text FROM reminders ORDER BY due").fetchall()

    def delete_reminder(self, reminder_id: int) -> bool:
        with self.conn:
            return (
                self.conn.execute("DELETE FROM reminders WHERE id=?", (reminder_id,)).rowcount > 0
            )

    def record_sent(self, chat_id: int, msg_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO sent VALUES (?,?,?)", (chat_id, msg_id, time.time())
            )

    def was_sent(self, chat_id: int, msg_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sent WHERE chat_id=? AND msg_id=?", (chat_id, msg_id)
        ).fetchone()
        return row is not None

    def sent_count(self, since: float, chat_id: int | None = None) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM sent WHERE ts>=? AND (? IS NULL OR chat_id=?)",
            (since, chat_id, chat_id),
        ).fetchone()
        return int(row[0])
