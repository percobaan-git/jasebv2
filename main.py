from __future__ import annotations

import asyncio

from telethon import TelegramClient

from bot.handlers import register_handlers
from core.client_pool import ClientPool
from core.config import BOT_SESSION_PATH, load_config
from core.login_flow import LoginFlowManager
from core.worker import WorkerManager
from storage.db import Database


async def main() -> None:
    cfg = load_config(require_bot=True)
    db = Database()
    db.init_defaults(cfg)
    db.prune_old_logs(days=14)
    added = db.sync_sessions_from_disk()
    if added:
        print(f"Auto-detect session baru: {', '.join(added)}")

    bot = TelegramClient(str(BOT_SESSION_PATH), cfg.api_id, cfg.api_hash)
    pool = ClientPool(cfg, db)
    login_flow = LoginFlowManager(cfg, db)

    async def notify_owner(text: str) -> None:
        await bot.send_message(cfg.owner_id, text)

    workers = WorkerManager(cfg, db, pool, notify=notify_owner)
    register_handlers(bot, cfg, db, pool, workers, login_flow)

    await bot.start(bot_token=cfg.bot_token)
    print("Bot Jaseb Modular aktif. Tekan Ctrl+C untuk berhenti.")

    try:
        await bot.run_until_disconnected()
    finally:
        print("Mematikan worker dan menutup koneksi...")
        await login_flow.cancel()
        await workers.stop_all()
        await pool.disconnect_all()
        if bot.is_connected():
            await bot.disconnect()
        db.close()
        print("Selesai.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
