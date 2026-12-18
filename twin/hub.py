"""Multi-user bot built on Telegram's official connected (business) bot API.

Nobody shares a login code or session: each person connects the bot in their own
Telegram settings and can disconnect it there at any time.
"""

import asyncio
import json
import logging
import os
import random
import re
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import policy, prompts
from .config import read_env_file
from .db import DB, open_db
from .llm import LLM, LLMError

log = logging.getLogger("hub")
MODES = ("off", "draft", "auto")
COOLDOWN = 600  # stay quiet for 10 minutes after the owner types in a chat

WELCOME = """👋 I can write replies for you in your Telegram chats.

Privacy: new messages from the chats you connect are sent to this bot's server and to \
the AI provider. The server operator can technically see them. Chat history is kept only \
in memory and is never saved to the database.

Send /agree to continue."""

HELP = """Setup
Telegram Settings → Chat Automation (or Business → Chatbots) → add this bot, pick the chats and allow replying.

REPLIES
/mode off|draft|auto – default mode
/chat <@user|name|id> off|draft|auto|default – mode for one chat
/chats – per-chat rules
/drafts – pending drafts
/pending – chats you haven't answered
/draft <chat> [hint] – write a draft now
/ok <n> – send draft n
/edit <n> <text> – send your own text instead
/no <n> – delete draft n

STYLE
/persona <text> – describe yourself
/away <text> | /away off – what you're doing now
/note <chat> <text> – private note about a contact

CONTROL
/pause 2h | /resume – pause replies
/stop – panic button, everything off
/quiet 23-7 | /quiet off – no auto replies at night (drafts instead)
/delay 3 12 – wait 3-12 s before replying
/timezone Asia/Kolkata – your time zone

SUMMARIES
/summary [6h] – summary of recent chats
/daily 22:30 | /daily off – automatic daily summary
/catchup <chat> – summary of one chat

TOOLS
/ask <question> – ask the AI
/tr <language> <text> – translate
/search <word> – search recent messages
/remind 30m <text> – reminder
/reminders | /unremind <n>
/status – your settings
/delete – erase all my data

Replies are written in the language of the person messaging you. Bots can't read old chat \
history, so summaries, search and catch-up only cover messages seen since the bot last restarted."""

USAGE = {
    "mode": "/mode off|draft|auto",
    "chat": "/chat <@user|name|id> off|draft|auto|default",
    "note": "/note <chat> <text>  (or: /note <chat> off)",
    "edit": "/edit <n> <text>",
    "ok": "/ok <n>",
    "no": "/no <n>",
    "pause": "/pause 30m  (units: s, m, h, d)",
    "quiet": "/quiet 23-7  or  /quiet off",
    "delay": "/delay <min> <max>  (seconds, 0-120)",
    "timezone": "/timezone Asia/Kolkata",
    "daily": "/daily 22:30  or  /daily off",
    "catchup": "/catchup <chat>",
    "ask": "/ask <question>",
    "tr": "/tr <language> <text>",
    "search": "/search <word>",
    "remind": "/remind 30m <text>",
    "unremind": "/unremind <n>",
    "draft": "/draft <chat> [hint]",
}


class Limit(Exception):
    pass


def duration(text: str) -> int:
    m = re.fullmatch(r"(\d+)([smhd])", text.strip().lower())
    if not m:
        raise ValueError("Use a duration like 30m, 2h or 1d.")
    return int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


class Hub:
    def __init__(self, token: str, db: DB, llm: LLM, daily_limit: int = 100) -> None:
        self.base = f"https://api.telegram.org/bot{token}/"
        self.db, self.llm, self.daily_limit = db, llm, daily_limit
        # Chat content lives only in memory.
        self.log: dict[tuple[int, int], deque[tuple[float, str, str]]] = {}
        self.names: dict[tuple[int, int], tuple[str, str]] = {}
        self.cids: dict[tuple[int, int], str] = {}
        self.unanswered: dict[tuple[int, int], str] = {}
        self.quiet_until: dict[tuple[int, int], float] = {}
        self.pending: dict[tuple[int, int], asyncio.Task[None]] = {}
        self.drafts: dict[int, tuple[int, str, int, str, str]] = {}
        self.seq = int(time.time())
        self.cmds = {
            name[2:]: getattr(self, name) for name in dir(self) if name.startswith("c_")
        }

    # ---------- Telegram plumbing ----------
    def _post(self, method: str, params: dict[str, Any]) -> Any:
        req = urllib.request.Request(
            self.base + method, json.dumps(params).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=70) as res:
            return json.load(res)["result"]

    async def api(self, method: str, **params: Any) -> Any:
        return await asyncio.to_thread(self._post, method, params)

    async def say(self, chat_id: int, text: str, **extra: Any) -> None:
        await self.api("sendMessage", chat_id=chat_id, text=text[:4000], **extra)

    # ---------- per-user settings ----------
    def get(self, uid: int, key: str, default: str = "") -> str:
        return self.db.get(f"u:{uid}:{key}", default)

    def put(self, uid: int, key: str, value: str) -> None:
        self.db.set(f"u:{uid}:{key}", value)

    def rules(self, uid: int) -> dict[str, dict[str, str]]:
        data: dict[str, dict[str, str]] = json.loads(self.get(uid, "rules", "{}"))
        return data

    def set_rule(self, uid: int, chat_id: int, field: str, value: str | None) -> None:
        rules = self.rules(uid)
        rule = rules.setdefault(str(chat_id), {})
        if value:
            rule[field] = value
        else:
            rule.pop(field, None)
        if not rule:
            del rules[str(chat_id)]
        self.put(uid, "rules", json.dumps(rules))

    def users(self) -> list[int]:
        users: list[int] = json.loads(self.db.get("hub:users", "[]"))
        return users

    def set_users(self, users: list[int]) -> None:
        self.db.set("hub:users", json.dumps(sorted(set(users))))

    def mode_for(self, uid: int, chat_id: int) -> str:
        rule = self.rules(uid).get(str(chat_id), {})
        return rule.get("mode") or self.get(uid, "mode", "draft")

    def paused(self, uid: int) -> bool:
        return float(self.get(uid, "paused", "0")) > time.time()

    def local_now(self, uid: int) -> datetime:
        try:
            return datetime.now(ZoneInfo(self.get(uid, "tz", "UTC")))
        except Exception:
            return datetime.now(timezone.utc)

    def in_quiet(self, uid: int) -> bool:
        quiet = self.get(uid, "quiet")
        if not quiet:
            return False
        a, b = map(int, quiet.split("-"))
        hour = self.local_now(uid).hour
        return a <= hour < b if a < b else (hour >= a or hour < b)

    def delay(self, uid: int) -> tuple[float, float]:
        lo, hi = map(float, self.get(uid, "delay", "3 8").split())
        return lo, hi

    def name_of(self, uid: int, chat_id: int) -> str:
        return self.names.get((uid, chat_id), (str(chat_id), ""))[0]

    def resolve(self, uid: int, ref: str) -> int:
        if re.fullmatch(r"-?\d+", ref):
            return int(ref)
        want = ref.lstrip("@").lower()
        for (u, chat_id), (name, username) in self.names.items():
            if u == uid and (username.lower() == want or name.lower().startswith(want)):
                return chat_id
        raise ValueError(
            f"I don't know \"{ref}\" yet. Use the numeric ID, or wait until they message you."
        )

    def forget(self, uid: int) -> None:
        for store in (self.log, self.names, self.cids, self.unanswered, self.quiet_until):
            for key in [k for k in store if k[0] == uid]:
                del store[key]
        for key, task in list(self.pending.items()):
            if key[0] == uid:
                task.cancel()
        self.drafts = {k: v for k, v in self.drafts.items() if v[0] != uid}
        if conn := self.get(uid, "conn"):
            self.db.set(f"conn:{conn}", "")
        self.db.delete_prefix(f"u:{uid}:")
        self.set_users([u for u in self.users() if u != uid])

    async def ai(self, uid: int, system: str, user: str) -> str:
        """Every AI call counts against the user's daily limit."""
        day = time.strftime("%Y-%m-%d")
        used_day, _, used = self.get(uid, "used").partition(" ")
        count = int(used) if used_day == day else 0
        if count >= self.daily_limit:
            raise Limit(f"Daily AI limit reached ({self.daily_limit}). Try again tomorrow.")
        self.put(uid, "used", f"{day} {count + 1}")
        return await self.llm.complete(system, user)

    def digest(self, uid: int, since: float, only: int | None = None) -> str:
        parts = []
        for (u, chat_id), lines in self.log.items():
            if u != uid or (only is not None and chat_id != only):
                continue
            rows = [f"{who}: {text}" for ts, who, text in lines if ts >= since]
            if rows:
                parts.append(f"## {self.name_of(u, chat_id)}\n" + "\n".join(rows))
        return "\n\n".join(parts)[-12000:]

    async def summarise(self, uid: int, since: float, only: int | None = None) -> str:
        text = self.digest(uid, since, only)
        if not text:
            return "Nothing to summarise: I only see messages that arrive while I'm running."
        return await self.ai(uid, prompts.SUMMARY, text)

    def transcript(self, uid: int, chat_id: int) -> str:
        return "\n".join(f"{who}: {t}" for _, who, t in list(self.log.get((uid, chat_id), []))[-20:])

    async def make_draft(self, uid: int, chat_id: int, hint: str = "") -> str:
        system = prompts.REPLY.format(
            persona=self.get(uid, "persona", "not set"),
            away=self.get(uid, "away", "not set"),
            note=self.rules(uid).get(str(chat_id), {}).get("note", "none"),
        )
        if hint:
            system += f"\n\nThe owner's instruction for this reply (follow it, never output SKIP): {hint}"
        return (await self.ai(uid, system, self.transcript(uid, chat_id)))[:4000]

    async def send_draft(self, uid: int, n: int, text: str | None = None) -> str:
        draft = self.drafts.get(n)
        if not draft or draft[0] != uid:
            return f"Draft #{n} not found (it may be old)."
        _, cid, chat_id, body, name = draft
        try:
            await self.api(
                "sendMessage", business_connection_id=cid, chat_id=chat_id, text=text or body
            )
        except urllib.error.HTTPError:
            return "Could not send (reply permission missing or the 24-hour window passed)."
        del self.drafts[n]
        self.unanswered.pop((uid, chat_id), None)
        return f"✅ Sent to {name}."

    # ---------- commands: replies ----------
    async def c_start(self, uid: int, arg: str) -> str:
        return HELP if self.get(uid, "agreed") else WELCOME

    async def c_help(self, uid: int, arg: str) -> str:
        return HELP

    async def c_agree(self, uid: int, arg: str) -> str:
        self.put(uid, "agreed", "1")
        self.set_users([*self.users(), uid])
        return "✅ All set.\n\n" + HELP

    async def c_mode(self, uid: int, arg: str) -> str:
        if arg.lower() not in MODES:
            raise ValueError
        self.put(uid, "mode", arg.lower())
        return f"✅ Default mode: {arg.lower()}"

    async def c_chat(self, uid: int, arg: str) -> str:
        ref, mode = arg.split()
        mode = mode.lower()
        if mode not in (*MODES, "default"):
            raise ValueError
        chat_id = self.resolve(uid, ref)
        self.set_rule(uid, chat_id, "mode", None if mode == "default" else mode)
        return f"✅ {self.name_of(uid, chat_id)}: {mode}"

    async def c_chats(self, uid: int, arg: str) -> str:
        rows = [
            f"• {self.name_of(uid, int(cid))} ({cid}): {r.get('mode', 'default')}"
            + (f" – note: {r['note']}" if r.get("note") else "")
            for cid, r in self.rules(uid).items()
        ]
        return "\n".join(rows) or "No per-chat rules. Everything follows /mode."

    async def c_note(self, uid: int, arg: str) -> str:
        ref, _, text = arg.partition(" ")
        if not ref:
            raise ValueError
        chat_id = self.resolve(uid, ref)
        clear = text.strip().lower() in ("", "off")
        self.set_rule(uid, chat_id, "note", None if clear else text.strip()[:500])
        return "✅ Note removed." if clear else "✅ Note saved."

    async def c_drafts(self, uid: int, arg: str) -> str:
        rows = [f"#{n} {d[4]}: {d[3][:80]}" for n, d in self.drafts.items() if d[0] == uid]
        return "\n".join(rows) or "No pending drafts."

    async def c_ok(self, uid: int, arg: str) -> str:
        return await self.send_draft(uid, int(arg))

    async def c_edit(self, uid: int, arg: str) -> str:
        n, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError
        return await self.send_draft(uid, int(n), text.strip()[:4000])

    async def c_no(self, uid: int, arg: str) -> str:
        draft = self.drafts.get(int(arg))
        if not draft or draft[0] != uid:
            return "Draft not found."
        del self.drafts[int(arg)]
        return "🗑 Draft deleted."

    async def c_pending(self, uid: int, arg: str) -> str:
        rows = [
            f"• {self.name_of(u, c)} ({c}): {text[:80]}"
            for (u, c), text in self.unanswered.items()
            if u == uid
        ]
        return "Waiting for your reply:\n" + "\n".join(rows) if rows else "You've answered everyone ✅"

    async def c_draft(self, uid: int, arg: str) -> str:
        ref, _, hint = arg.partition(" ")
        if not ref:
            raise ValueError
        chat_id = self.resolve(uid, ref)
        cid = self.cids.get((uid, chat_id))
        if not cid or not self.log.get((uid, chat_id)):
            return "I haven't seen messages from that chat yet."
        answer = await self.make_draft(uid, chat_id, hint.strip())
        self.seq += 1
        name = self.name_of(uid, chat_id)
        self.drafts[self.seq] = (uid, cid, chat_id, answer, name)
        return f"📝 Draft #{self.seq} for {name}:\n{answer}\n\n/ok {self.seq}  |  /edit {self.seq} <text>  |  /no {self.seq}"

    # ---------- commands: style ----------
    async def c_persona(self, uid: int, arg: str) -> str:
        if not arg:
            return f"Persona: {self.get(uid, 'persona', 'not set')}"
        self.put(uid, "persona", arg)
        return "✅ Persona saved."

    async def c_away(self, uid: int, arg: str) -> str:
        if not arg:
            return f"Status: {self.get(uid, 'away', 'not set')}"
        self.put(uid, "away", "" if arg.lower() == "off" else arg)
        return "✅ Status cleared." if arg.lower() == "off" else "✅ Status saved."

    # ---------- commands: control ----------
    async def c_pause(self, uid: int, arg: str) -> str:
        self.put(uid, "paused", str(time.time() + duration(arg)))
        return f"⏸ Paused for {arg}. /resume to undo."

    async def c_resume(self, uid: int, arg: str) -> str:
        self.put(uid, "paused", "0")
        return "▶️ Resumed."

    async def c_stop(self, uid: int, arg: str) -> str:
        self.put(uid, "mode", "off")
        for key in [k for k in self.pending if k[0] == uid]:
            self.pending.pop(key).cancel()
        self.drafts = {k: v for k, v in self.drafts.items() if v[0] != uid}
        return "🛑 Everything is off and drafts are cleared. /mode draft turns it back on."

    async def c_quiet(self, uid: int, arg: str) -> str:
        if arg.lower() == "off":
            self.put(uid, "quiet", "")
            return "✅ Quiet hours off."
        m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", arg)
        if not m or int(m[1]) > 23 or int(m[2]) > 24:
            raise ValueError
        self.put(uid, "quiet", f"{int(m[1])}-{int(m[2])}")
        return f"✅ Between {m[1]}:00 and {m[2]}:00 I'll only make drafts (check /timezone)."

    async def c_delay(self, uid: int, arg: str) -> str:
        lo, hi = map(float, arg.split())
        if not 0 <= lo <= hi <= 120:
            raise ValueError
        self.put(uid, "delay", f"{lo} {hi}")
        return f"✅ I'll wait {lo:g}-{hi:g} seconds before replying."

    async def c_timezone(self, uid: int, arg: str) -> str:
        try:
            ZoneInfo(arg)
        except Exception:
            raise ValueError from None
        self.put(uid, "tz", arg)
        return f"✅ Time zone: {arg}"

    # ---------- commands: summaries & tools ----------
    async def c_summary(self, uid: int, arg: str) -> str:
        since = time.time() - duration(arg) if arg else self.local_now(uid).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()
        return await self.summarise(uid, since)

    async def c_daily(self, uid: int, arg: str) -> str:
        if arg.lower() == "off":
            self.put(uid, "daily", "")
            return "✅ Daily summary off."
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", arg):
            raise ValueError
        self.put(uid, "daily", arg)
        return f"✅ Daily summary at {arg} ({self.get(uid, 'tz', 'UTC')})."

    async def c_catchup(self, uid: int, arg: str) -> str:
        if not arg:
            raise ValueError
        return await self.summarise(uid, 0, self.resolve(uid, arg.split()[0]))

    async def c_ask(self, uid: int, arg: str) -> str:
        if not arg:
            raise ValueError
        return await self.ai(uid, prompts.ASK, arg)

    async def c_tr(self, uid: int, arg: str) -> str:
        lang, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError
        return await self.ai(uid, prompts.TRANSLATE.format(lang=lang), text)

    async def c_search(self, uid: int, arg: str) -> str:
        if not arg:
            raise ValueError
        hits = [
            f"{self.name_of(u, c)}: {who}: {text[:100]}"
            for (u, c), lines in self.log.items()
            if u == uid
            for _, who, text in lines
            if arg.lower() in text.lower()
        ]
        return "\n".join(hits[:15]) or "No matches in the messages I've seen."

    def reminders(self, uid: int) -> list[list[Any]]:
        items: list[list[Any]] = json.loads(self.get(uid, "reminders", "[]"))
        return sorted(items)

    async def c_remind(self, uid: int, arg: str) -> str:
        when, _, text = arg.partition(" ")
        if not text.strip():
            raise ValueError("Add some text. " + USAGE["remind"])
        items = self.reminders(uid)
        if len(items) >= 50:
            return "Too many reminders; delete some with /unremind."
        items.append([time.time() + duration(when), text.strip()[:300]])
        self.put(uid, "reminders", json.dumps(items))
        return f"⏰ I'll remind you in {when}."

    async def c_reminders(self, uid: int, arg: str) -> str:
        tz = self.local_now(uid).tzinfo
        rows = [
            f"{i}. {datetime.fromtimestamp(due, tz):%d %b %H:%M} – {text}"
            for i, (due, text) in enumerate(self.reminders(uid), 1)
        ]
        return "\n".join(rows) or "No reminders."

    async def c_unremind(self, uid: int, arg: str) -> str:
        items = self.reminders(uid)
        n = int(arg)
        if not 1 <= n <= len(items):
            return "No such reminder."
        del items[n - 1]
        self.put(uid, "reminders", json.dumps(items))
        return "🗑 Reminder deleted."

    async def c_status(self, uid: int, arg: str) -> str:
        used_day, _, used = self.get(uid, "used").partition(" ")
        count = used if used_day == time.strftime("%Y-%m-%d") else "0"
        pause = "yes" if self.paused(uid) else "no"
        return (
            f"Connected: {'yes' if self.get(uid, 'conn') else 'no'}\n"
            f"Mode: {self.get(uid, 'mode', 'draft')}   Paused: {pause}\n"
            f"Quiet hours: {self.get(uid, 'quiet') or 'off'}   Delay: {self.get(uid, 'delay', '3 8')} s\n"
            f"Daily summary: {self.get(uid, 'daily') or 'off'}   Time zone: {self.get(uid, 'tz', 'UTC')}\n"
            f"Persona: {self.get(uid, 'persona', 'not set')}\nStatus: {self.get(uid, 'away') or 'not set'}\n"
            f"AI calls today: {count}/{self.daily_limit}"
        )

    async def c_delete(self, uid: int, arg: str) -> str:
        self.forget(uid)
        return "🗑 Your data is deleted. Also disconnect the bot in Telegram Settings."

    # ---------- updates ----------
    async def command(self, msg: dict[str, Any]) -> None:
        if msg["chat"]["type"] != "private" or not msg.get("text", "").startswith("/"):
            return
        uid = msg["from"]["id"]
        head, _, arg = msg["text"].partition(" ")
        name = head[1:].split("@")[0].lower()
        arg = arg.strip()[:2000]
        free = ("start", "help", "agree", "delete")
        try:
            if name not in self.cmds:
                out = HELP
            elif not self.get(uid, "agreed") and name not in free:
                out = WELCOME
            else:
                out = await self.cmds[name](uid, arg)
        except (ValueError, IndexError) as exc:
            out = str(exc) or "Usage: " + USAGE.get(name, "/help")
        except Limit as exc:
            out = str(exc)
        except LLMError:
            out = "❌ The AI is unavailable right now. Please try again."
        await self.say(uid, out)

    async def connection(self, conn: dict[str, Any]) -> None:
        uid, cid = conn["user"]["id"], conn["id"]
        can_reply = bool((conn.get("rights") or {}).get("can_reply"))
        on = conn["is_enabled"]
        self.db.set(f"conn:{cid}", f"{uid} {int(can_reply)}" if on else "")
        self.put(uid, "conn", cid if on else "")
        if not on:
            text = "The bot was disconnected."
        elif not can_reply:
            text = "Connected, but replying is not allowed. Turn on \"reply to messages\" in Settings."
        else:
            text = "✅ Connected!" if self.get(uid, "agreed") else WELCOME
        try:
            await self.say(conn["user_chat_id"], text)
        except urllib.error.HTTPError:
            log.info("could not notify user %s", uid)

    async def incoming(self, msg: dict[str, Any]) -> None:
        cid = msg["business_connection_id"]
        saved = self.db.get(f"conn:{cid}")
        if not saved:  # e.g. fresh database: ask Telegram once
            await self.connection(await self.api("getBusinessConnection", business_connection_id=cid))
            saved = self.db.get(f"conn:{cid}")
        if not saved:
            return
        uid, can_reply = map(int, saved.split())
        if not self.get(uid, "agreed"):
            return
        chat_id, sender = msg["chat"]["id"], msg["from"]
        key = (uid, chat_id)
        text = msg.get("text") or msg.get("caption") or "[media]"
        shown = "[sensitive message hidden]" if policy.is_sensitive(text) else text
        mine = sender["id"] == uid
        chat = msg["chat"]
        name = " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) or chat.get("title", str(chat_id))
        self.names[key] = (name, chat.get("username", ""))
        self.cids[key] = cid
        lines = self.log.setdefault(key, deque(maxlen=50))
        lines.append((time.time(), "ME" if mine else "THEM", shown))
        if old := self.pending.pop(key, None):
            old.cancel()
        if mine:
            self.unanswered.pop(key, None)
            if not msg.get("sender_business_bot"):
                self.quiet_until[key] = time.time() + COOLDOWN
            return
        self.unanswered[key] = shown
        if self.mode_for(uid, chat_id) == "off" or self.paused(uid) or sender.get("is_bot"):
            return
        if not can_reply or time.time() < self.quiet_until.get(key, 0):
            return
        if shown != text or text == "[media]":
            await self.say(uid, f"⚠️ {name} sent something I won't answer. Please check it yourself.")
            return
        self.pending[key] = asyncio.create_task(self.reply(uid, chat_id, cid, name))

    async def reply(self, uid: int, chat_id: int, cid: str, name: str) -> None:
        try:
            await asyncio.sleep(random.uniform(*self.delay(uid)))
            answer = await self.make_draft(uid, chat_id)
            mode = self.mode_for(uid, chat_id)
            if not self.get(uid, "conn") or mode == "off" or self.paused(uid):
                return
            if mode == "auto" and self.in_quiet(uid):
                mode = "draft"
            last = self.unanswered.get((uid, chat_id), "")
            if answer.strip(" .\"'").upper() == "SKIP":
                await self.say(uid, f"🤔 Please reply to {name} yourself:\n{last[:500]}")
            elif mode == "auto":
                await self.api("sendMessage", business_connection_id=cid, chat_id=chat_id, text=answer)
                self.log[(uid, chat_id)].append((time.time(), "ME", answer))
                self.unanswered.pop((uid, chat_id), None)
            else:
                self.seq += 1
                self.drafts[self.seq] = (uid, cid, chat_id, answer, name)
                buttons = [
                    {"text": "✅ Send", "callback_data": f"ok {self.seq}"},
                    {"text": "🗑 Delete", "callback_data": f"no {self.seq}"},
                ]
                await self.say(
                    uid,
                    f"{name}: {last[:500]}\n\nDraft #{self.seq}:\n{answer}",
                    reply_markup={"inline_keyboard": [buttons]},
                )
        except Limit as exc:
            log.info("limit: %s", exc)
        except LLMError as exc:
            log.warning("llm failed: %s", exc)
            await self.say(uid, f"❌ I couldn't write a reply to {name} right now.")
        except Exception:
            log.exception("reply failed")

    async def button(self, query: dict[str, Any]) -> None:
        action, _, num = query["data"].partition(" ")
        uid = query["from"]["id"]
        if action == "ok":
            note = await self.send_draft(uid, int(num))
        else:
            draft = self.drafts.get(int(num))
            if draft and draft[0] == uid:
                del self.drafts[int(num)]
            note = "Deleted."
        await self.api("answerCallbackQuery", callback_query_id=query["id"], text=note[:190])

    async def handle(self, update: dict[str, Any]) -> None:
        if "message" in update:
            await self.command(update["message"])
        elif "business_connection" in update:
            await self.connection(update["business_connection"])
        elif "business_message" in update:
            await self.incoming(update["business_message"])
        elif "callback_query" in update:
            await self.button(update["callback_query"])

    # ---------- background ----------
    async def tick(self) -> None:
        """Due reminders and daily summaries."""
        for uid in self.users():
            try:
                now = time.time()
                items = self.reminders(uid)
                if due := [r for r in items if r[0] <= now]:
                    self.put(uid, "reminders", json.dumps([r for r in items if r[0] > now]))
                    for _, text in due:
                        await self.say(uid, f"⏰ {text}")
                daily, local = self.get(uid, "daily"), self.local_now(uid)
                today = local.strftime("%Y-%m-%d")
                if daily and self.get(uid, "daily_last") != today and local.strftime("%H:%M") >= daily.zfill(5):
                    self.put(uid, "daily_last", today)
                    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
                    await self.say(uid, "🗓 Daily summary\n\n" + await self.summarise(uid, midnight.timestamp()))
            except (Limit, LLMError, urllib.error.URLError) as exc:
                log.info("tick skipped for %s: %s", uid, type(exc).__name__)
            except Exception:
                log.exception("tick failed")

    async def scheduler(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(30)

    async def poll(self) -> None:
        offset = 0
        kinds = ["message", "business_connection", "business_message", "callback_query"]
        while True:
            try:
                updates = await self.api("getUpdates", offset=offset, timeout=50, allowed_updates=kinds)
            except Exception as exc:  # never log the URL: it contains the token
                log.warning("getUpdates failed: %s", type(exc).__name__)
                await asyncio.sleep(5)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    await self.handle(update)
                except Exception:
                    log.exception("update failed")

    async def run(self) -> None:
        try:
            menu = [(n, f"/{n}") for n in ("help", "mode", "status", "drafts", "pending", "summary", "pause", "stop")]
            await self.api("setMyCommands", commands=[{"command": c, "description": d} for c, d in menu])
        except Exception as exc:
            log.warning("setMyCommands failed: %s", type(exc).__name__)
        await asyncio.gather(self.poll(), self.scheduler())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    read_env_file(Path(".env"))
    env = os.environ
    need = ["BOT_TOKEN", "LLM_BASE_URL", "LLM_MODEL"]
    if "DYNO" in env and not (env.get("MONGODB_URI") or env.get("DATABASE_URL")):
        need.append("MONGODB_URI")
    if missing := [k for k in need if not env.get(k)]:
        raise SystemExit(f"Config missing: {', '.join(missing)}")
    llm = LLM(
        env["LLM_BASE_URL"].rstrip("/"), env.get("LLM_API_KEY", ""), env["LLM_MODEL"], env.get("LLM_FALLBACK_MODEL", "")
    )
    db = open_db(env.get("MONGODB_URI") or env.get("DATABASE_URL") or "hub.db")
    asyncio.run(Hub(env["BOT_TOKEN"], db, llm, int(env.get("DAILY_LIMIT", "100"))).run())


if __name__ == "__main__":
    main()
