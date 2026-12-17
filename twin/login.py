"""Run on YOUR OWN computer: python -m twin.login  ->  prints TG_SESSION."""

import os
from pathlib import Path

from telethon.sessions import StringSession
from telethon.sync import TelegramClient

from .config import read_env_file


def main() -> None:
    read_env_file(Path(".env"))
    api_id = int(os.environ.get("TG_API_ID") or input("TG_API_ID: "))
    api_hash = os.environ.get("TG_API_HASH") or input("TG_API_HASH: ")
    with TelegramClient(StringSession(), api_id, api_hash) as client:
        print("\nTG_SESSION (password jaisa secret hai, kisi ko mat dena):\n")
        print(client.session.save())


if __name__ == "__main__":
    main()
