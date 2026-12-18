"""MongoDB backend checked against a tiny in-memory stand-in for pymongo collections."""

import re
from typing import Any

from twin.mongo import MongoDB


def _match(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for k, cond in query.items():
        v = doc.get(k)
        if isinstance(cond, dict):
            for op, arg in cond.items():
                ok = {"$gte": lambda: v is not None and v >= arg, "$ne": lambda: v != arg,
                      "$regex": lambda: bool(re.match(arg, str(v)))}[op]()
                if not ok:
                    return False
        elif v != cond:
            return False
    return True


class Cursor(list):  # type: ignore[type-arg]
    def sort(self, key: str, direction: int) -> "Cursor":
        return Cursor(sorted(self, key=lambda d: d[key]))


class Coll:
    def __init__(self) -> None:
        self.docs: dict[Any, dict[str, Any]] = {}

    def create_index(self, *_: Any) -> None: ...

    def find_one(self, q: dict[str, Any]) -> dict[str, Any] | None:
        return next((d for d in self.docs.values() if _match(d, q)), None)

    def find(self, q: dict[str, Any] | None = None) -> Cursor:
        return Cursor(d for d in self.docs.values() if _match(d, q or {}))

    def insert_one(self, doc: dict[str, Any]) -> None:
        self.docs[doc["_id"]] = doc

    def update_one(self, q: dict[str, Any], upd: dict[str, Any], upsert: bool = False) -> None:
        doc = self.find_one(q)
        if doc is None:
            if not upsert:
                return
            doc = {"_id": q["_id"]}
            self.docs[q["_id"]] = doc
            doc.update(upd.get("$setOnInsert", {}))
        doc.update(upd.get("$set", {}))

    def find_one_and_update(self, q: dict[str, Any], upd: dict[str, Any], **_: Any) -> dict[str, Any]:
        doc = self.docs.setdefault(q["_id"], {"_id": q["_id"], "n": 0})
        doc["n"] += upd["$inc"]["n"]
        return doc

    def delete_one(self, q: dict[str, Any]) -> Any:
        doc = self.find_one(q)
        if doc:
            del self.docs[doc["_id"]]
        return type("R", (), {"deleted_count": int(bool(doc))})

    def delete_many(self, q: dict[str, Any]) -> None:
        for d in self.find(q):
            del self.docs[d["_id"]]

    def count_documents(self, q: dict[str, Any]) -> int:
        return len(self.find(q))


class FakeDB:
    def __init__(self) -> None:
        self.c: dict[str, Coll] = {}

    def __getattr__(self, name: str) -> Coll:
        return self.c.setdefault(name, Coll())


def make() -> MongoDB:
    db = MongoDB.__new__(MongoDB)
    db.d = FakeDB()
    return db


def test_settings_and_prefix() -> None:
    db = make()
    db.set("u:1:mode", "auto")
    db.set("u:1:a.b", "x")
    db.set("u:2:mode", "off")
    assert db.get("u:1:mode") == "auto" and db.get("missing", "d") == "d"
    db.delete_prefix("u:1:")
    assert db.get("u:1:mode") == "" and db.get("u:2:mode") == "off"


def test_chats_drafts_reminders_sent() -> None:
    db = make()
    assert db.chat_mode(5) is None and db.note(5) == ""
    db.set_chat_mode(5, "auto")
    db.set_note(5, "dost")
    assert db.chat_mode(5) == "auto" and db.note(5) == "dost" and db.chat_modes() == [(5, "auto")]
    db.set_chat_mode(5, None)
    assert db.chat_modes() == []
    a, b = db.add_draft(5, "hi"), db.add_draft(6, "yo")
    assert (a, b) == (1, 2) and db.draft(a) == (5, "hi")
    db.clear_chat_drafts(5)
    assert db.drafts() == [(2, 6, "yo")] and db.delete_draft(2) and not db.delete_draft(2)
    r = db.add_reminder(20.0, "b")
    db.add_reminder(10.0, "a")
    assert [x[2] for x in db.reminders()] == ["a", "b"] and db.delete_reminder(r)
    db.record_sent(1, 2)
    db.record_sent(1, 2)
    assert db.was_sent(1, 2) and not db.was_sent(1, 3)
    assert db.sent_count(0) == 1 and db.sent_count(0, 9) == 0
