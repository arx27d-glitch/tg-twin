"""MongoDB storage: same interface as db.DB, so the bots work with either."""

import re
import time
from typing import Any


class MongoDB:
    def __init__(self, uri: str, name: str = "tgtwin") -> None:
        from pymongo import MongoClient

        self.client: Any = MongoClient(uri, serverSelectionTimeoutMS=15000)
        self.name = name
        self.d: Any = self.client[name] if name else self.client.get_default_database()
        self.d.sent.create_index("ts")

    def _next(self, counter: str) -> int:
        doc = self.d.counters.find_one_and_update(
            {"_id": counter}, {"$inc": {"n": 1}}, upsert=True, return_document=True
        )
        return int(doc["n"])

    def get(self, key: str, default: str = "") -> str:
        doc = self.d.settings.find_one({"_id": key})
        return str(doc["value"]) if doc else default

    def set(self, key: str, value: str) -> None:
        self.d.settings.update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)

    def delete_prefix(self, prefix: str) -> None:
        self.d.settings.delete_many({"_id": {"$regex": "^" + re.escape(prefix)}})

    def _chat(self, chat_id: int) -> dict[str, Any]:
        return self.d.chats.find_one({"_id": chat_id}) or {}

    def chat_mode(self, chat_id: int) -> str | None:
        return self._chat(chat_id).get("mode") or None

    def set_chat_mode(self, chat_id: int, mode: str | None) -> None:
        self.d.chats.update_one({"_id": chat_id}, {"$set": {"mode": mode}}, upsert=True)

    def chat_modes(self) -> list[tuple[int, str]]:
        return [(c["_id"], c["mode"]) for c in self.d.chats.find({"mode": {"$ne": None}}) if c.get("mode")]

    def note(self, chat_id: int) -> str:
        return str(self._chat(chat_id).get("note", ""))

    def set_note(self, chat_id: int, note: str) -> None:
        self.d.chats.update_one({"_id": chat_id}, {"$set": {"note": note}}, upsert=True)

    def add_draft(self, chat_id: int, text: str) -> int:
        n = self._next("drafts")
        self.d.drafts.insert_one({"_id": n, "chat_id": chat_id, "text": text})
        return n

    def draft(self, draft_id: int) -> tuple[int, str] | None:
        doc = self.d.drafts.find_one({"_id": draft_id})
        return (doc["chat_id"], doc["text"]) if doc else None

    def drafts(self) -> list[tuple[int, int, str]]:
        return [(x["_id"], x["chat_id"], x["text"]) for x in self.d.drafts.find().sort("_id", 1)]

    def delete_draft(self, draft_id: int) -> bool:
        return bool(self.d.drafts.delete_one({"_id": draft_id}).deleted_count)

    def clear_chat_drafts(self, chat_id: int) -> None:
        self.d.drafts.delete_many({"chat_id": chat_id})

    def add_reminder(self, due: float, text: str) -> int:
        n = self._next("reminders")
        self.d.reminders.insert_one({"_id": n, "due": due, "text": text})
        return n

    def reminders(self) -> list[tuple[int, float, str]]:
        return [(x["_id"], x["due"], x["text"]) for x in self.d.reminders.find().sort("due", 1)]

    def delete_reminder(self, reminder_id: int) -> bool:
        return bool(self.d.reminders.delete_one({"_id": reminder_id}).deleted_count)

    def record_sent(self, chat_id: int, msg_id: int) -> None:
        self.d.sent.update_one(
            {"_id": f"{chat_id}:{msg_id}"},
            {"$setOnInsert": {"chat_id": chat_id, "ts": time.time()}},
            upsert=True,
        )

    def was_sent(self, chat_id: int, msg_id: int) -> bool:
        return self.d.sent.find_one({"_id": f"{chat_id}:{msg_id}"}) is not None

    def sent_count(self, since: float, chat_id: int | None = None) -> int:
        query: dict[str, Any] = {"ts": {"$gte": since}}
        if chat_id is not None:
            query["chat_id"] = chat_id
        return int(self.d.sent.count_documents(query))
