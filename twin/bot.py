"""Telegram event handling: auto-reply, owner commands, summaries, reminders."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from . import policy, prompts
from .config import Config
from .db import DB
from .llm import LLM, LLMError

log = logging.getLogger("twin")

TELEGRAM_SERVICE_ID = 777000  # login codes arrive here: never read or forward it
MANUAL_COOLDOWN = 600  # stay quiet for 10 min after the owner types in a chat
MAX_AUTO_PER_CHAT_HOUR = 15
HISTORY_LIMIT = 30
SUMMARY_MAX_CHATS = 40
SUMMARY_MAX_MESSAGES = 300

HELP = """TG Twin commands (sirf Saved Messages mein kaam karte hain)

REPLY
.mode off|draft|auto : default mode
.chat @user off|draft|auto|default : ek insaan ke liye mode
.chats : per-chat rules
.drafts : pending drafts
.pending : kis ko reply baaki hai
.draft @user mana kar do : aapke hint se draft
.ok 3 : draft 3 bhej do
.edit 3 naya text : apna text bhejo
.no 3 : draft delete

STYLE
.persona text : apne baare mein batao
.away text | .away off : abhi kya kar rahe ho
.note @user text : is insaan ke baare mein note

CONTROL
.pause 2h | .resume : thodi der band
.stop : panic button, sab off
.quiet 23-7 | .quiet off : raat ko auto reply band
.delay 3 12 : reply se pehle 3-12 sec wait

SUMMARY
.summary : aaj kis se kya baat hui
.summary 6h : pichle 6 ghante
.daily 22:30 | .daily off : roz automatic summary
.catchup @user : ek chat ki summary

TOOLS
.ask sawaal : AI se poocho
.tr english text : translate
.search word : apne saare messages mein dhundo
.remind 30m chai : reminder
.reminders | .unremind 2
.status : current settings
.help"""


def display_name(entity: Any) -> str:
    parts = [getattr(entity, "first_name", None), getattr(entity, "last_name", None)]
    name = " ".join(p for p in parts if p)
    return name or getattr(entity, "title", None) or str(getattr(entity, "id", "unknown"))


def transcript(messages: list[Any], name: str) -> str:
    """Oldest-first transcript of the text messages."""
    lines = []
    for m in messages:
        who = "ME" if m.out else name
        text = m.raw_text or "[media]"
        if policy.is_sensitive(text):
            text = "[sensitive message hidden]"
        lines.append(f"{who}: {text}")
    return "\n".join(lines)


def split_message(text: str, limit: int = 4000) -> list[str]:
    return [text[i : i + limit] for i in range(0, len(text), limit)]


class Twin:
    def __init__(self, client: Any, cfg: Config, db: DB, llm: LLM) -> None:
        self.client = client
        self.cfg = cfg
        self.db = db
        self.llm = llm
        self.me_id = 0
        self.pending: dict[int, asyncio.Task[None]] = {}
        self.jobs: set[asyncio.Task[None]] = set()
        self.commands: dict[str, Callable[[str], Awaitable[str]]] = {
            "help": self.cmd_help,
            "mode": self.cmd_mode,
            "chat": self.cmd_chat,
            "chats": self.cmd_chats,
            "drafts": self.cmd_drafts,
            "draft": self.cmd_draft,
            "pending": self.cmd_pending,
            "ok": self.cmd_ok,
            "edit": self.cmd_edit,
            "no": self.cmd_no,
            "persona": self.cmd_persona,
            "away": self.cmd_away,
            "note": self.cmd_note,
            "pause": self.cmd_pause,
            "resume": self.cmd_resume,
            "stop": self.cmd_stop,
            "quiet": self.cmd_quiet,
            "delay": self.cmd_delay,
            "summary": self.cmd_summary,
            "daily": self.cmd_daily,
            "catchup": self.cmd_catchup,
            "ask": self.cmd_ask,
            "tr": self.cmd_tr,
            "search": self.cmd_search,
            "remind": self.cmd_remind,
            "reminders": self.cmd_reminders,
            "unremind": self.cmd_unremind,
            "status": self.cmd_status,
        }

    async def tell(self, text: str) -> None:
        """Send text to the owner's Saved Messages."""
        for part in split_message(text):
            await self.client.send_message("me", part, parse_mode=None, link_preview=False)

    def mode_for(self, chat_id: int) -> str:
        return self.db.chat_mode(chat_id) or self.db.get("mode", "off")

    def paused(self) -> bool:
        return time.time() < float(self.db.get("paused_until", "0"))

    # ---------------------------------------------------------------- incoming

    async def on_incoming(self, event: Any) -> None:
        if not event.is_private or event.chat_id in (self.me_id, TELEGRAM_SERVICE_ID):
            return
        sender = await event.get_sender()
        if sender is None or getattr(sender, "bot", False) or getattr(sender, "support", False):
            return
        chat_id: int = event.chat_id
        if self.mode_for(chat_id) == "off" or self.paused():
            return
        # Debounce: if they send five messages in a row, answer once.
        if old := self.pending.pop(chat_id, None):
            old.cancel()
        task = asyncio.create_task(self.respond(chat_id, display_name(sender)))
        self.pending[chat_id] = task

        def done(t: asyncio.Task[None]) -> None:
            if self.pending.get(chat_id) is t:
                del self.pending[chat_id]

        task.add_done_callback(done)

    def owner_active(self, messages: list[Any]) -> bool:
        """True if the owner personally wrote in this chat recently (newest first)."""
        cutoff = datetime.now(UTC) - timedelta(seconds=MANUAL_COOLDOWN)
        return any(
            m.out and m.date > cutoff and not self.db.was_sent(m.chat_id, m.id) for m in messages
        )

    async def respond(self, chat_id: int, name: str) -> None:
        low, high = map(float, self.db.get("delay", "3 12").split())
        await asyncio.sleep(random.uniform(low, high))
        try:
            messages = await self.client.get_messages(chat_id, limit=HISTORY_LIMIT)
            if not messages or messages[0].out or self.owner_active(messages):
                return
            unanswered = []
            for m in messages:
                if m.out:
                    break
                unanswered.append(m)
            incoming = "\n".join(m.raw_text or "" for m in unanswered)
            if any(policy.is_sensitive(m.raw_text or "") for m in messages):
                if policy.is_sensitive(incoming):
                    await self.tell(f"⚠️ {name} ka message sensitive lag raha hai, khud dekho:\n\n{incoming}")
                else:
                    await self.tell(f"⚠️ {name} se recent chat mein sensitive baat hai, khud reply karo.")
                return
            if not incoming.strip():
                await self.tell(f"📎 {name} ne media bheja hai, khud dekh lo.")
                return

            system = prompts.REPLY.format(
                persona=self.db.get("persona", "not set"),
                away=self.db.get("away", "not set"),
                note=self.db.note(chat_id) or "none",
            )
            reply = await self.llm.complete(system, transcript(list(reversed(messages)), name))
            if reply.strip(" .\"'").upper() == "SKIP":
                await self.tell(f"🤔 {name} ko kya bolun samajh nahi aaya, khud reply karo:\n\n{incoming}")
                return

            # Re-check: things may have changed while the model was thinking.
            latest = await self.client.get_messages(chat_id, limit=1)
            mode = self.mode_for(chat_id)
            if not latest or latest[0].id != messages[0].id or mode == "off" or self.paused():
                return

            quiet = policy.in_quiet_hours(self.db.get("quiet"), datetime.now(self.cfg.tz))
            limited = self.db.sent_count(time.time() - 3600, chat_id) >= MAX_AUTO_PER_CHAT_HOUR
            if mode == "auto" and not quiet and not limited:
                async with self.client.action(chat_id, "typing"):
                    await asyncio.sleep(min(len(reply) / 15, 8))
                sent = await self.client.send_message(chat_id, reply, parse_mode=None)
                self.db.record_sent(chat_id, sent.id)
            else:
                self.db.clear_chat_drafts(chat_id)
                n = self.db.add_draft(chat_id, reply)
                await self.tell(
                    f"📝 Draft {n} for {name}\n\nUnhone likha:\n{incoming}\n\nReply:\n{reply}\n\n"
                    f".ok {n}  |  .edit {n} <text>  |  .no {n}"
                )
        except asyncio.CancelledError:
            raise
        except LLMError as exc:
            await self.tell(f"❌ {name} ko reply nahi bana: {exc}")
        except Exception:
            log.exception("auto-reply failed for chat %s", chat_id)

    # ---------------------------------------------------------------- commands

    async def on_command(self, event: Any) -> None:
        msg = event.message
        text: str = msg.raw_text or ""
        # Forwarded text is someone else's words and must never run as a command.
        if event.chat_id != self.me_id or msg.fwd_from or not text.startswith("."):
            return
        parts = text[1:].split(maxsplit=1)
        handler = self.commands.get(parts[0].lower()) if parts else None
        if handler is None:
            return

        async def run() -> None:
            try:
                out = await handler(parts[1].strip() if len(parts) > 1 else "")
            except (ValueError, LLMError) as exc:
                out = f"❌ {exc}"
            except Exception as exc:
                log.exception("command failed: %s", parts[0])
                out = f"❌ Error: {type(exc).__name__}: {exc}"
            await self.tell(out)

        task = asyncio.create_task(run())
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    async def resolve(self, ref: str) -> int:
        if not ref:
            raise ValueError("@username ya user id do")
        entity = await self.client.get_entity(int(ref) if ref.isdecimal() else ref)
        chat_id = int(entity.id)
        if chat_id == TELEGRAM_SERVICE_ID:
            raise ValueError("Ye chat blocked hai")
        return chat_id

    async def cmd_help(self, _: str) -> str:
        return HELP

    async def cmd_mode(self, arg: str) -> str:
        if arg not in policy.MODES:
            raise ValueError(".mode off | draft | auto")
        self.db.set("mode", arg)
        return f"✅ Default mode: {arg}"

    async def cmd_chat(self, arg: str) -> str:
        ref, _, mode = arg.partition(" ")
        mode = mode.strip()
        if mode not in (*policy.MODES, "default"):
            raise ValueError(".chat @user off | draft | auto | default")
        self.db.set_chat_mode(await self.resolve(ref), None if mode == "default" else mode)
        return f"✅ {ref}: {mode}"

    async def cmd_chats(self, _: str) -> str:
        rows = self.db.chat_modes()
        return "\n".join(f"{c}: {m}" for c, m in rows) or "Koi per-chat rule nahi hai"

    async def cmd_drafts(self, _: str) -> str:
        rows = self.db.drafts()
        return "\n\n".join(f"#{i} → {c}\n{t}" for i, c, t in rows) or "Koi draft nahi hai"

    async def cmd_draft(self, arg: str) -> str:
        ref, _, hint = arg.partition(" ")
        chat_id = await self.resolve(ref)
        messages = await self.client.get_messages(chat_id, limit=HISTORY_LIMIT)
        if not messages:
            raise ValueError("Is chat mein kuch nahi hai")
        system = prompts.REPLY.format(
            persona=self.db.get("persona", "not set"),
            away=self.db.get("away", "not set"),
            note=self.db.note(chat_id) or "none",
        )
        if hint:
            system += f"\n\nThe owner's instruction for this reply (follow it, do not SKIP): {hint}"
        reply = await self.llm.complete(system, transcript(list(reversed(messages)), "THEM"))
        if reply.strip(" .\"'").upper() == "SKIP":
            return "🤔 Hint do: .draft @user haan bol do"
        self.db.clear_chat_drafts(chat_id)
        n = self.db.add_draft(chat_id, reply)
        return f"📝 Draft {n} ({ref}):\n{reply}\n\n.ok {n}  |  .edit {n} <text>  |  .no {n}"

    async def cmd_pending(self, _: str) -> str:
        rows: list[str] = []
        async for dialog in self.client.iter_dialogs(limit=200):
            last = dialog.message
            if (
                not dialog.is_user
                or dialog.id in (self.me_id, TELEGRAM_SERVICE_ID)
                or getattr(dialog.entity, "bot", False)
                or last is None
                or last.out
            ):
                continue
            text = last.raw_text or "[media]"
            if policy.is_sensitive(text):
                text = "[sensitive message hidden]"
            rows.append(f"• {display_name(dialog.entity)}: {text[:80]}")
            if len(rows) == 15:
                break
        return "\n".join(["Reply baaki:", *rows]) if rows else "Sabko reply ho gaya ✅"

    async def _send_draft(self, draft_id: int, text: str | None) -> str:
        draft = self.db.draft(draft_id)
        if draft is None:
            raise ValueError(f"Draft {draft_id} nahi mila (naya message aane pe purana hat jaata hai)")
        await self.client.send_message(draft[0], text or draft[1], parse_mode=None)
        self.db.delete_draft(draft_id)
        return "✅ Bhej diya"

    async def cmd_ok(self, arg: str) -> str:
        return await self._send_draft(int(arg), None)

    async def cmd_edit(self, arg: str) -> str:
        num, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError(".edit 3 naya text")
        return await self._send_draft(int(num), text.strip())

    async def cmd_no(self, arg: str) -> str:
        return "🗑 Delete ho gaya" if self.db.delete_draft(int(arg)) else "Draft nahi mila"

    async def cmd_persona(self, arg: str) -> str:
        if arg:
            self.db.set("persona", arg)
        return f"Persona: {self.db.get('persona', 'not set')}"

    async def cmd_away(self, arg: str) -> str:
        if arg:
            self.db.set("away", "not set" if arg.lower() == "off" else arg)
        return f"Status: {self.db.get('away', 'not set')}"

    async def cmd_note(self, arg: str) -> str:
        ref, _, note = arg.partition(" ")
        chat_id = await self.resolve(ref)
        if note.strip():
            self.db.set_note(chat_id, note.strip())
        return f"Note ({ref}): {self.db.note(chat_id) or 'none'}"

    async def cmd_pause(self, arg: str) -> str:
        self.db.set("paused_until", str(time.time() + policy.parse_duration(arg)))
        return f"⏸ {arg} ke liye paused"

    async def cmd_resume(self, _: str) -> str:
        self.db.set("paused_until", "0")
        return "▶️ Chalu"

    async def cmd_stop(self, _: str) -> str:
        self.db.set("mode", "off")
        for chat_id, _mode in self.db.chat_modes():
            self.db.set_chat_mode(chat_id, None)
        for task in self.pending.values():
            task.cancel()
        return "🛑 Sab auto reply aur drafts band. Per-chat rules bhi hata diye."

    async def cmd_quiet(self, arg: str) -> str:
        if arg.lower() == "off":
            self.db.set("quiet", "")
            return "Quiet hours off"
        policy.parse_quiet(arg)
        self.db.set("quiet", arg)
        return f"🌙 {arg} ke beech auto ki jagah draft banega"

    async def cmd_delay(self, arg: str) -> str:
        values = [float(x) for x in arg.split()]
        if len(values) != 2 or not 0 <= values[0] <= values[1] <= 600:
            raise ValueError(".delay 3 12")
        self.db.set("delay", f"{values[0]} {values[1]}")
        return f"✅ Delay: {values[0]:g}-{values[1]:g} sec"

    async def summarise_since(self, since: datetime) -> str:
        sections: list[str] = []
        skipped = 0
        async for dialog in self.client.iter_dialogs():
            entity = dialog.entity
            if (
                not dialog.is_user
                or dialog.id in (self.me_id, TELEGRAM_SERVICE_ID)
                or getattr(entity, "bot", False)
                or dialog.date is None
                or dialog.date < since
            ):
                continue
            if len(sections) >= SUMMARY_MAX_CHATS:
                skipped += 1
                continue
            messages = []
            async for m in self.client.iter_messages(entity, limit=SUMMARY_MAX_MESSAGES):
                if m.date < since:
                    break
                messages.append(m)
            if not messages:
                continue
            name = display_name(entity)
            try:
                body = await self.llm.complete(
                    prompts.SUMMARY, transcript(list(reversed(messages)), name)
                )
            except LLMError as exc:
                body = f"(summary nahi bani: {exc})"
            sections.append(f"👤 {name}  ({len(messages)} messages)\n{body}")
        if not sections:
            return "Is time mein kisi se baat nahi hui."
        out = f"📋 {len(sections)} logon se baat hui\n\n" + "\n\n".join(sections)
        if skipped:
            out += f"\n\n({skipped} aur chats limit ki wajah se chhoot gaye)"
        return out

    def midnight(self) -> datetime:
        return datetime.now(self.cfg.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    async def cmd_summary(self, arg: str) -> str:
        if arg:
            since = datetime.now(UTC) - timedelta(seconds=policy.parse_duration(arg))
        else:
            since = self.midnight()
        return await self.summarise_since(since)

    async def cmd_daily(self, arg: str) -> str:
        if arg.lower() == "off":
            self.db.set("daily", "")
            return "Daily summary off"
        at = policy.parse_clock(arg)
        self.db.set("daily", at)
        return f"✅ Roz {at} pe summary aayegi"

    async def cmd_catchup(self, arg: str) -> str:
        chat_id = await self.resolve(arg)
        messages = await self.client.get_messages(chat_id, limit=100)
        if not messages:
            return "Is chat mein kuch nahi hai"
        return await self.llm.complete(prompts.SUMMARY, transcript(list(reversed(messages)), "THEM"))

    async def cmd_ask(self, arg: str) -> str:
        if not arg:
            raise ValueError(".ask sawaal")
        return await self.llm.complete(prompts.ASK, arg)

    async def cmd_tr(self, arg: str) -> str:
        lang, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError(".tr english kya haal hai")
        return await self.llm.complete(prompts.TRANSLATE.format(lang=lang), text)

    async def cmd_search(self, arg: str) -> str:
        if not arg:
            raise ValueError(".search word")
        hits = []
        async for m in self.client.iter_messages(None, search=arg, limit=30):
            if m.chat_id in (self.me_id, TELEGRAM_SERVICE_ID):
                continue
            chat = await m.get_chat()
            day = m.date.astimezone(self.cfg.tz).strftime("%d %b")
            hits.append(f"{day} | {display_name(chat)}: {(m.raw_text or '')[:150]}")
            if len(hits) == 15:
                break
        return "\n".join(hits) or "Kuch nahi mila"

    async def cmd_remind(self, arg: str) -> str:
        when, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError(".remind 30m chai peeni hai")
        n = self.db.add_reminder(time.time() + policy.parse_duration(when), text.strip())
        return f"⏰ Reminder {n} set ({when})"

    async def cmd_reminders(self, _: str) -> str:
        rows = self.db.reminders()
        return (
            "\n".join(
                f"#{i} {datetime.fromtimestamp(due, self.cfg.tz):%d %b %H:%M}  {t}"
                for i, due, t in rows
            )
            or "Koi reminder nahi hai"
        )

    async def cmd_unremind(self, arg: str) -> str:
        return "🗑 Hata diya" if self.db.delete_reminder(int(arg)) else "Reminder nahi mila"

    async def cmd_status(self, _: str) -> str:
        return (
            f"Mode: {self.db.get('mode', 'off')}{'  (paused)' if self.paused() else ''}\n"
            f"Per-chat rules: {len(self.db.chat_modes())}\n"
            f"Quiet: {self.db.get('quiet') or 'off'}\n"
            f"Delay: {self.db.get('delay', '3 12')} sec\n"
            f"Daily summary: {self.db.get('daily') or 'off'}\n"
            f"Auto replies (24h): {self.db.sent_count(time.time() - 86400)}\n"
            f"Pending drafts: {len(self.db.drafts())}\n"
            f"Model: {self.cfg.llm_model}"
        )

    # --------------------------------------------------------------- scheduler

    async def tick(self) -> None:
        for reminder_id, due, text in self.db.reminders():
            if due <= time.time():
                await self.tell(f"⏰ Reminder: {text}")
                self.db.delete_reminder(reminder_id)
        now = datetime.now(self.cfg.tz)
        if policy.summary_due(self.db.get("daily"), self.db.get("daily_last"), now):
            report = await self.summarise_since(self.midnight())
            await self.tell(report)
            self.db.set("daily_last", now.date().isoformat())

    async def scheduler(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(30)
