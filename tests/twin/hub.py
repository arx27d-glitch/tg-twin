"""Multi-user bot on Telegram's official connected (business) bot API.

Nobody shares a login code or session: each person connects the bot in their own
Telegram settings and can disconnect it there at any time.
"""

import asyncio
import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

from . import policy, prompts
from .config import read_env_file
from .db import DB, open_db
from .llm import LLM, LLMError

log = logging.getLogger("hub")
COOLDOWN = 600  # quiet for 10 min after the owner types in a chat
WAIT = 6  # debounce: answer a burst of messages once

WELCOME = """👋 Main aapki taraf se AI reply bana sakta hoon.

Privacy: connected chats ke naye messages is bot ke server aur AI provider tak jaate hain. \
Server chalane wala technically inhe dekh sakta hai. Message history database mein save nahi hoti.

Manzoor ho to /agree bhejo."""

HELP = """Connect: Telegram Settings mein "Chat Automation" (ya Business > Chatbots) kholo, \
is bot ka username daalo, chats chuno aur reply permission do.

/draft : pehle aapko dikhaunga
/auto : seedha reply karunga
/off : band
/persona text : apne baare mein
/away text : abhi kya kar rahe ho
/status : settings
/delete : mera saara data hatao"""


class Hub:
    def __init__(self, token: str, db: DB, llm: LLM, daily_limit: int = 100) -> None:
        self.base = f"https://api.telegram.org/bot{token}/"
        self.db, self.llm, self.daily_limit = db, llm, daily_limit
        self.history: dict[tuple[int, int], deque[str]] = {}
        self.quiet_until: dict[tuple[int, int], float] = {}
        self.pending: dict[tuple[int, int], asyncio.Task[None]] = {}
        self.drafts: dict[str, tuple[int, str, int, str]] = {}
        self.seq = int(time.time())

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

    def get(self, uid: int, key: str, default: str = "") -> str:
        return self.db.get(f"u:{uid}:{key}", default)

    def put(self, uid: int, key: str, value: str) -> None:
        self.db.set(f"u:{uid}:{key}", value)

    def forget(self, uid: int) -> None:
        for store in (self.history, self.quiet_until):
            for key in [k for k in store if k[0] == uid]:
                del store[key]
        for key, task in list(self.pending.items()):
            if key[0] == uid:
                task.cancel()
        self.drafts = {k: v for k, v in self.drafts.items() if v[0] != uid}
        if conn := self.get(uid, "conn"):
            self.db.set(f"conn:{conn}", "")
        self.db.delete_prefix(f"u:{uid}:")

    async def command(self, msg: dict[str, Any]) -> None:
        if msg["chat"]["type"] != "private":
            return
        uid = msg["from"]["id"]
        cmd, _, arg = msg.get("text", "").partition(" ")
        cmd, arg = cmd.lower(), arg.strip()[:500]
        if cmd == "/delete":
            self.forget(uid)
            out = "🗑 Data hata diya. Telegram Settings se bot bhi disconnect kar do."
        elif cmd == "/agree":
            self.put(uid, "agreed", "1")
            out = "✅ Ho gaya.\n\n" + HELP
        elif not self.get(uid, "agreed"):
            out = WELCOME
        elif cmd in ("/off", "/draft", "/auto"):
            self.put(uid, "mode", cmd[1:])
            out = f"✅ Mode: {cmd[1:]}"
        elif cmd in ("/persona", "/away") and arg:
            self.put(uid, cmd[1:], arg)
            out = "✅ Save ho gaya"
        elif cmd == "/status":
            connected = "haan" if self.get(uid, "conn") else "nahi"
            out = (
                f"Connected: {connected}\nMode: {self.get(uid, 'mode', 'draft')}\n"
                f"Persona: {self.get(uid, 'persona', 'not set')}\nAway: {self.get(uid, 'away', 'not set')}"
            )
        else:
            out = HELP
        await self.say(msg["chat"]["id"], out)

    async def connection(self, conn: dict[str, Any]) -> None:
        uid, cid = conn["user"]["id"], conn["id"]
        can_reply = bool((conn.get("rights") or {}).get("can_reply"))
        on = conn["is_enabled"]
        self.db.set(f"conn:{cid}", f"{uid} {int(can_reply)}" if on else "")
        self.put(uid, "conn", cid if on else "")
        if not on:
            text = "Bot disconnect ho gaya."
        elif not can_reply:
            text = "Connected, par reply permission band hai. Settings mein on karo."
        else:
            text = "✅ Connected!" if self.get(uid, "agreed") else WELCOME
        try:
            await self.say(conn["user_chat_id"], text)
        except urllib.error.HTTPError:
            log.info("could not notify user %s", uid)

    async def incoming(self, msg: dict[str, Any]) -> None:
        cid = msg["business_connection_id"]
        saved = self.db.get(f"conn:{cid}")
        if not saved:  # e.g. a fresh database: ask Telegram once
            await self.connection(await self.api("getBusinessConnection", business_connection_id=cid))
            saved = self.db.get(f"conn:{cid}")
        if not saved:
            return
        uid, can_reply = map(int, saved.split())
        if not self.get(uid, "agreed") or self.get(uid, "mode", "draft") == "off":
            return
        chat_id = msg["chat"]["id"]
        key = (uid, chat_id)
        text = msg.get("text") or msg.get("caption") or "[media]"
        history = self.history.setdefault(key, deque(maxlen=20))
        mine = msg["from"]["id"] == uid
        hidden = "[sensitive message hidden]" if policy.is_sensitive(text) else text
        history.append(f"{'ME' if mine else 'THEM'}: {hidden}")
        if old := self.pending.pop(key, None):
            old.cancel()
        if mine:
            if not msg.get("sender_business_bot"):
                self.quiet_until[key] = time.time() + COOLDOWN
            return
        if not can_reply or msg["from"].get("is_bot") or time.time() < self.quiet_until.get(key, 0):
            return
        name = msg["from"].get("first_name", "Contact")
        if text == "[media]" or any("[sensitive" in line for line in history):
            await self.say(uid, f"⚠️ {name} ka message aap khud dekho.")
            return
        self.pending[key] = asyncio.create_task(self.reply(uid, chat_id, cid, name, text))

    async def reply(self, uid: int, chat_id: int, cid: str, name: str, text: str) -> None:
        try:
            await asyncio.sleep(WAIT)
            day = time.strftime("%Y-%m-%d")
            used_day, _, used = self.get(uid, "used").partition(" ")
            count = int(used) if used_day == day else 0
            if count >= self.daily_limit:
                return
            self.put(uid, "used", f"{day} {count + 1}")
            system = prompts.REPLY.format(
                persona=self.get(uid, "persona", "not set"),
                away=self.get(uid, "away", "not set"),
                note="none",
            )
            answer = await self.llm.complete(system, "\n".join(self.history.get((uid, chat_id), [])))
            mode = self.get(uid, "mode", "draft")
            if not self.get(uid, "conn") or mode == "off":
                return
            if answer.strip(" .\"'").upper() == "SKIP":
                await self.say(uid, f"🤔 {name} ko aap khud reply karo:\n{text}")
            elif mode == "auto":
                await self.api("sendMessage", business_connection_id=cid, chat_id=chat_id, text=answer[:4000])
            else:
                self.seq += 1
                self.drafts[str(self.seq)] = (uid, cid, chat_id, answer[:4000])
                buttons = [
                    {"text": "✅ Bhejo", "callback_data": f"ok {self.seq}"},
                    {"text": "🗑 Hatao", "callback_data": f"no {self.seq}"},
                ]
                await self.say(
                    uid,
                    f"{name}: {text[:500]}\n\nDraft:\n{answer}",
                    reply_markup={"inline_keyboard": [buttons]},
                )
        except LLMError as exc:
            log.warning("llm failed: %s", exc)
            await self.say(uid, f"❌ {name} ka reply abhi nahi bana.")
        except Exception:
            log.exception("reply failed")

    async def button(self, query: dict[str, Any]) -> None:
        action, _, num = query["data"].partition(" ")
        draft = self.drafts.get(num)
        note = "Draft purana ho gaya"
        if draft and draft[0] == query["from"]["id"]:
            del self.drafts[num]
            note = "Hata diya"
            if action == "ok":
                _, cid, chat_id, text = draft
                try:
                    await self.api("sendMessage", business_connection_id=cid, chat_id=chat_id, text=text)
                    note = "Bhej diya"
                except urllib.error.HTTPError:
                    note = "Nahi gaya (permission ya 24h limit)"
        await self.api("answerCallbackQuery", callback_query_id=query["id"], text=note)

    async def handle(self, update: dict[str, Any]) -> None:
        if "message" in update:
            await self.command(update["message"])
        elif "business_connection" in update:
            await self.connection(update["business_connection"])
        elif "business_message" in update:
            await self.incoming(update["business_message"])
        elif "callback_query" in update:
            await self.button(update["callback_query"])

    async def run(self) -> None:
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


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    read_env_file(Path(".env"))
    env = os.environ
    need = ["BOT_TOKEN", "LLM_BASE_URL", "LLM_MODEL"] + (["MONGODB_URI"] if "DYNO" in env and not env.get("DATABASE_URL") else [])
    if missing := [k for k in need if not env.get(k)]:
        raise SystemExit(f"Config missing: {', '.join(missing)}")
    llm = LLM(
        env["LLM_BASE_URL"].rstrip("/"),
        env.get("LLM_API_KEY", ""),
        env["LLM_MODEL"],
        env.get("LLM_FALLBACK_MODEL", ""),
    )
    hub = Hub(env["BOT_TOKEN"], open_db(env.get("MONGODB_URI") or env.get("DATABASE_URL") or "hub.db"), llm, int(env.get("DAILY_LIMIT", "100")))
    asyncio.run(hub.run())


if __name__ == "__main__":
    main()
