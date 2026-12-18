"""Multi-user hub: consent, drafts, auto mode, commands, reminders, deletion."""

import asyncio
import tempfile
import time
from typing import Any

from twin.db import DB
from twin.hub import Hub


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return "haan"


def setup() -> tuple[Hub, list[tuple[str, dict[str, Any]]], FakeLLM]:
    llm = FakeLLM()
    hub = Hub("t", DB(tempfile.mktemp()), llm, daily_limit=50)  # type: ignore[arg-type]
    sent: list[tuple[str, dict[str, Any]]] = []
    hub._post = lambda m, p: sent.append((m, p)) or {}  # type: ignore[method-assign,func-returns-value]
    return hub, sent, llm


def cmd(text: str) -> dict[str, Any]:
    return {"message": {"chat": {"id": 1, "type": "private"}, "from": {"id": 1}, "text": text}}


def biz(sender: int, text: str, **extra: Any) -> dict[str, Any]:
    chat = {"id": 9, "first_name": "Rahul", "username": "rahul"}
    return {"business_message": {"business_connection_id": "c", "chat": chat, "from": {"id": sender}, "text": text, **extra}}


async def connect(hub: Hub) -> None:
    conn = {"id": "c", "user": {"id": 1}, "user_chat_id": 1, "rights": {"can_reply": True}, "is_enabled": True}
    await hub.handle({"business_connection": conn})
    await hub.handle(cmd("/agree"))
    await hub.handle(cmd("/delay 0 0"))


def last(sent: list[tuple[str, dict[str, Any]]]) -> str:
    return str(sent[-1][1].get("text", ""))


def test_consent_gate_and_draft_flow() -> None:
    async def run() -> None:
        hub, sent, llm = setup()
        await hub.handle({"business_connection": {"id": "c", "user": {"id": 1}, "user_chat_id": 1,
                                                   "rights": {"can_reply": True}, "is_enabled": True}})
        await hub.handle(cmd("/mode auto"))
        assert "agree" in last(sent).lower() and hub.get(1, "mode") == ""
        await hub.handle(cmd("/agree"))
        await hub.handle(cmd("/delay 0 0"))
        await hub.handle(biz(9, "kal aaoge?"))
        await hub.pending[(1, 9)]
        assert "reply_markup" in sent[-1][1] and "same language" in llm.calls[-1][0]
        n = hub.seq
        await hub.handle({"callback_query": {"id": "q", "data": f"ok {n}", "from": {"id": 2}}})
        assert n in hub.drafts  # someone else cannot send it
        await hub.handle({"callback_query": {"id": "q", "data": f"ok {n}", "from": {"id": 1}}})
        assert sent[-2][1]["business_connection_id"] == "c" and n not in hub.drafts
    asyncio.run(run())


def test_auto_quiet_pause_and_stop() -> None:
    async def run() -> None:
        hub, sent, _ = setup()
        await connect(hub)
        await hub.handle(cmd("/mode auto"))
        await hub.handle(biz(9, "yo"))
        await hub.pending[(1, 9)]
        assert sent[-1][1]["text"] == "haan" and "business_connection_id" in sent[-1][1]
        await hub.handle(cmd("/chat rahul off"))
        n = len(sent)
        await hub.handle(biz(9, "hello"))
        assert not hub.pending and len(sent) == n  # chat rule beats default mode
        await hub.handle(cmd("/chat rahul default"))
        await hub.handle(cmd("/pause 1h"))
        await hub.handle(biz(9, "again"))
        assert not hub.pending
        await hub.handle(cmd("/resume"))
        await hub.handle(cmd("/stop"))
        assert hub.get(1, "mode") == "off"
    asyncio.run(run())


def test_commands_reminders_summary_and_delete() -> None:
    async def run() -> None:
        hub, sent, _ = setup()
        await connect(hub)
        await hub.handle(biz(9, "meet at 5"))
        await hub.pending[(1, 9)]
        for text, expect in [
            ("/quiet 23-7", "drafts"), ("/quiet 9", "Usage"), ("/timezone Asia/Kolkata", "Kolkata"),
            ("/timezone Mars/Base", "Usage"), ("/daily 22:30", "22:30"), ("/note @rahul close friend", "saved"),
            ("/chats", "close friend"), ("/pending", "Rahul"), ("/search meet", "meet at 5"),
            ("/summary", "haan"), ("/catchup rahul", "haan"), ("/tr hindi hello", "haan"),
            ("/ask what is 2+2", "haan"), ("/remind 1h tea", "remind you"), ("/reminders", "tea"),
            ("/draft rahul say no", "Draft #"), ("/drafts", "Rahul"), ("/status", "Time zone: Asia/Kolkata"),
        ]:
            await hub.handle(cmd(text))
            assert expect.lower() in last(sent).lower(), (text, last(sent))
        hub.put(1, "reminders", f'[[{time.time() - 1}, "due now"]]')
        await hub.tick()
        assert last(sent) == "⏰ due now"
        await hub.handle(cmd("/delete"))
        assert not hub.get(1, "agreed") and not hub.log and hub.users() == []
    asyncio.run(run())
