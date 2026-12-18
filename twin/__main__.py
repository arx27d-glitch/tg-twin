"""Entry point: python -m twin"""

import asyncio
import logging
import os
import signal

from telethon import TelegramClient, events
from telethon.sessions import StringSession

from .bot import Twin
from .config import load
from .db import open_db
from .llm import LLM


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.umask(0o077)  # session file and database readable by the owner only
    cfg = load()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)

    session = StringSession(cfg.session) if cfg.session else str(cfg.data_dir / "twin")
    client = TelegramClient(session, cfg.api_id, cfg.api_hash)
    llm = LLM(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model, cfg.llm_fallback_model)
    twin = Twin(client, cfg, open_db(cfg.database_url or cfg.data_dir / "twin.db"), llm)

    if cfg.session:  # never prompt on a server
        await client.connect()
        if not await client.is_user_authorized():
            raise SystemExit("TG_SESSION expire ho gaya: `python -m twin.login` se naya banao")
    else:
        await client.start()  # first run asks for phone, code and 2FA password
    # Heroku sends SIGTERM on every restart: disconnect cleanly.
    loop = asyncio.get_running_loop()
    if os.name != "nt":
        loop.add_signal_handler(signal.SIGTERM, lambda: loop.create_task(client.disconnect()))
    twin.me_id = (await client.get_me()).id
    client.add_event_handler(twin.on_incoming, events.NewMessage(incoming=True))
    client.add_event_handler(twin.on_command, events.NewMessage(outgoing=True))

    scheduler = asyncio.create_task(twin.scheduler())
    logging.getLogger("twin").info("Chalu hai. Telegram > Saved Messages mein .help likho")
    try:
        await client.run_until_disconnected()
    finally:
        scheduler.cancel()


if __name__ == "__main__":
    asyncio.run(main())
