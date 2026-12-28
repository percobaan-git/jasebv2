"""CLI cadangan untuk login akun tanpa batas MAX_AKUN. Pakai: python login.py"""
from __future__ import annotations

import asyncio

from telethon import TelegramClient

from core.config import SESSIONS_DIR, load_config
from storage.db import Database


async def main() -> None:
    cfg = load_config(require_bot=False)
    db = Database()
    db.init_defaults(cfg)

    suggested = db.next_account_name()
    raw = input(f"Nama slot akun (Enter untuk '{suggested}'): ").strip()
    name = raw or suggested
    if not name.replace("_", "").isalnum():
        print("Nama akun hanya boleh huruf, angka, dan underscore.")
        db.close()
        return

    session_base = SESSIONS_DIR / name
    client = TelegramClient(str(session_base), cfg.api_id, cfg.api_hash)
    await client.start()
    me = await client.get_me()
    label = (me.first_name or name).strip()[:32]
    await client.disconnect()

    db.upsert_account(name=name, session_path=str(session_base), label=label)
    db.close()
    print(f"Tersimpan: {name} ({label}) -> {session_base}.session")


if __name__ == "__main__":
    asyncio.run(main())
