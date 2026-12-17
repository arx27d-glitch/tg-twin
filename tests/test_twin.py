"""Unit tests. They use a fake Telegram client and a fake LLM: no network needed."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from twin import bot as botmod
from twin import policy
from twin.bot import Twin
from twin.config import Config
from twin.db import DB
from twin.llm import LLMError

CHAT, ME = 42, 1


def msg(text: str, out: bool = False, id: int = 10, age: int = 5) -> Any:
    return NS(raw_text=text, out=out, id=id, chat_id=CHAT,
              date=datetime.now(UTC) - timedelta(seconds=age))


@pytest.fixture
def twin(tmp_path: Path) -> Twin:
    client = MagicMock()
    client.send_message = AsyncMock(return_value=NS(id=99))
    client.get_messages = AsyncMock(return_value=[msg("kya haal hai")])
    client.get_entity = AsyncMock(return_value=NS(id=CHAT))
    llm = MagicMock()
    llm.complete = AsyncMock(return_value="badhiya bhai")
    cfg = Config(1, "h", "http://x", "", "m", ZoneInfo("Asia/Kolkata"), tmp_path)
    t = Twin(client, cfg, DB(":memory:"), llm)
    t.me_id = ME
    t.db.set("delay", "0 0")
    return t


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(botmod.asyncio, "sleep", AsyncMock())


def respond(t: Twin, mode: str) -> list[Any]:
    t.db.set("mode", mode)
    asyncio.run(t.respond(CHAT, "Rahul"))
    return [c.args for c in t.client.send_message.call_args_list]


def test_auto_sends(twin: Twin) -> None:
    assert respond(twin, "auto") == [(CHAT, "badhiya bhai")]
    assert twin.db.was_sent(CHAT, 99)


def test_draft_goes_to_saved_messages(twin: Twin) -> None:
    sent = respond(twin, "draft")
    assert [s[0] for s in sent] == ["me"]
    assert twin.db.drafts() == [(1, CHAT, "badhiya bhai")]


def test_off_sends_nothing(twin: Twin) -> None:
    assert respond(twin, "off") == []


@pytest.mark.parametrize("text", ["OTP bhejo", "5000 paise chahiye", "code 482913", "upi id do"])
def test_sensitive_never_reaches_llm(twin: Twin, text: str) -> None:
    twin.client.get_messages.return_value = [msg(text)]
    assert [s[0] for s in respond(twin, "auto")] == ["me"]
    twin.llm.complete.assert_not_called()


def test_sensitive_history_never_reaches_llm(twin: Twin) -> None:
    twin.client.get_messages.return_value = [msg("ok?"), msg("password hai abc", out=True, age=9999)]
    twin.db.record_sent(CHAT, 10)
    assert [s[0] for s in respond(twin, "auto")] == ["me"]
    twin.llm.complete.assert_not_called()


def test_owner_recently_active(twin: Twin) -> None:
    twin.client.get_messages.return_value = [msg("hi"), msg("main dekhta", out=True, id=9)]
    assert respond(twin, "auto") == []


def test_bot_own_reply_is_not_owner_activity(twin: Twin) -> None:
    twin.db.record_sent(CHAT, 9)
    twin.client.get_messages.return_value = [msg("aur?"), msg("badhiya", out=True, id=9)]
    assert (CHAT, "badhiya bhai") in respond(twin, "auto")


def test_skip_notifies_owner(twin: Twin) -> None:
    twin.llm.complete.return_value = "SKIP"
    assert [s[0] for s in respond(twin, "auto")] == ["me"]


def test_new_message_while_thinking_aborts(twin: Twin) -> None:
    twin.client.get_messages.side_effect = [[msg("a")], [msg("b", id=11)]]
    assert respond(twin, "auto") == []


def test_rate_limit_falls_back_to_draft(twin: Twin) -> None:
    for i in range(botmod.MAX_AUTO_PER_CHAT_HOUR):
        twin.db.record_sent(CHAT, 1000 + i)
    assert [s[0] for s in respond(twin, "auto")] == ["me"]


def test_llm_failure_notifies_owner(twin: Twin) -> None:
    twin.llm.complete.side_effect = LLMError("down")
    assert [s[0] for s in respond(twin, "auto")] == ["me"]


@pytest.mark.parametrize("chat_id,bot", [(777000, False), (ME, False), (CHAT, True)])
def test_ignored_senders(twin: Twin, chat_id: int, bot: bool) -> None:
    twin.db.set("mode", "auto")
    event = NS(is_private=True, chat_id=chat_id, get_sender=AsyncMock(return_value=NS(bot=bot)))
    asyncio.run(twin.on_incoming(event))
    assert not twin.pending


def command(t: Twin, text: str, chat_id: int = ME, fwd: Any = None) -> None:
    async def go() -> None:
        await t.on_command(NS(chat_id=chat_id, message=NS(raw_text=text, fwd_from=fwd)))
        await asyncio.gather(*t.jobs)

    asyncio.run(go())


def test_command_in_saved_messages(twin: Twin) -> None:
    command(twin, ".mode draft")
    assert twin.db.get("mode") == "draft"


def test_command_in_other_chat_ignored(twin: Twin) -> None:
    command(twin, ".mode auto", chat_id=CHAT)
    assert twin.db.get("mode", "off") == "off"


def test_forwarded_command_ignored(twin: Twin) -> None:
    command(twin, ".mode auto", fwd=object())
    assert twin.db.get("mode", "off") == "off"


def test_ok_sends_draft(twin: Twin) -> None:
    n = twin.db.add_draft(CHAT, "haan")
    command(twin, f".ok {n}")
    assert twin.client.send_message.call_args_list[0].args == (CHAT, "haan")
    assert twin.db.drafts() == []


def test_edit_sends_new_text(twin: Twin) -> None:
    n = twin.db.add_draft(CHAT, "haan")
    command(twin, f".edit {n} nahi yaar")
    assert twin.client.send_message.call_args_list[0].args == (CHAT, "nahi yaar")


def test_stop_clears_overrides(twin: Twin) -> None:
    twin.db.set_chat_mode(CHAT, "auto")
    command(twin, ".stop")
    assert twin.mode_for(CHAT) == "off"


@pytest.mark.parametrize("cmd", [
    ".help", ".status", ".chats", ".drafts", ".persona student hoon", ".away gym",
    ".note @r college friend", ".chat @r draft", ".pause 2h", ".resume", ".quiet 23-7",
    ".delay 3 12", ".daily 22:30", ".ask hi", ".tr english namaste", ".remind 5m chai",
    ".reminders", ".catchup @r",
])
def test_commands_do_not_error(twin: Twin, cmd: str) -> None:
    command(twin, cmd)
    assert "❌" not in twin.client.send_message.call_args.args[1]


@pytest.mark.parametrize(
    "cmd", [".mode lol", ".pause soon", ".quiet 99", ".daily 25:99", ".ok abc", ".ok 77"]
)
def test_bad_input_is_reported(twin: Twin, cmd: str) -> None:
    command(twin, cmd)
    assert "❌" in twin.client.send_message.call_args.args[1]


def test_summary_includes_only_todays_users(twin: Twin) -> None:
    now = datetime.now(UTC)

    async def dialogs() -> Any:
        yield NS(is_user=True, id=CHAT, date=now, entity=NS(first_name="Rahul"))
        yield NS(is_user=True, id=777000, date=now, entity=NS(first_name="Telegram"))
        yield NS(is_user=False, id=-5, date=now, entity=NS(title="Group"))
        yield NS(is_user=True, id=43, date=now - timedelta(days=5), entity=NS(first_name="Old"))

    async def messages(*_: Any, **__: Any) -> Any:
        yield msg("kal milte hai")
        yield msg("purana", age=999_999)

    twin.client.iter_dialogs = dialogs
    twin.client.iter_messages = messages
    out = asyncio.run(twin.summarise_since(now - timedelta(hours=1)))
    assert "1 logon" in out and "Rahul  (1 messages)" in out


def test_due_reminder_fires_once(twin: Twin) -> None:
    twin.db.add_reminder(0, "chai")
    asyncio.run(twin.tick())
    asyncio.run(twin.tick())
    assert twin.client.send_message.call_count == 1


@pytest.mark.parametrize("hour,expected", [(23, True), (3, True), (7, False), (15, False)])
def test_quiet_hours(hour: int, expected: bool) -> None:
    assert policy.in_quiet_hours("23-7", datetime(2026, 1, 1, hour)) is expected


def test_summary_due() -> None:
    now = datetime(2026, 1, 2, 22, 31)
    assert policy.summary_due("22:30", "2026-01-01", now)
    assert not policy.summary_due("22:30", "2026-01-02", now)
    assert not policy.summary_due("", "", now)


def test_transcript_hides_sensitive_messages() -> None:
    out = botmod.transcript([msg("OTP 482913 hai"), msg("chalo kal", out=True)], "Rahul")
    assert "482913" not in out
    assert "[sensitive message hidden]" in out and "ME: chalo kal" in out


@pytest.mark.parametrize("cmd", [".summary", ".catchup @r"])
def test_summary_commands_redact_before_llm(twin: Twin, cmd: str) -> None:
    secret = msg("password hai hunter", age=0)

    async def dialogs() -> Any:
        yield NS(is_user=True, id=CHAT, date=datetime.now(UTC), entity=NS(first_name="R"))

    async def messages(*_: Any, **__: Any) -> Any:
        yield secret

    twin.client.iter_dialogs = dialogs
    twin.client.iter_messages = messages
    twin.client.get_messages.return_value = [secret]
    twin.midnight = lambda: datetime.now(UTC) - timedelta(hours=1)  # type: ignore[method-assign]
    command(twin, cmd)
    assert "hunter" not in twin.llm.complete.call_args.args[1]
