from __future__ import annotations

import asyncio
from telethon import TelegramClient, errors

from core.config import Config
from storage.db import Database


class SessionUnavailableError(RuntimeError):
    """Raised when an account session is revoked, missing, or logged out."""


class ClientPool:
    """Manages Telethon client instances with per-account locks and clean shutdown."""

    def __init__(self, cfg: Config, db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self._clients: dict[str, TelegramClient] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, account_name: str) -> asyncio.Lock:
        lock = self._locks.get(account_name)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[account_name] = lock
        return lock

    async def get_client(self, account_name: str) -> TelegramClient:
        async with self._lock_for(account_name):
            acc = self.db.get_account(account_name)
            if not acc:
                raise SessionUnavailableError(f"Akun {account_name} tidak ditemukan di DB")

            client = self._clients.get(account_name)
            if client is None:
                client = TelegramClient(
                    acc["session_path"],
                    self.cfg.api_id,
                    self.cfg.api_hash,
                    flood_sleep_threshold=0,
                )
                self._clients[account_name] = client

            if not client.is_connected():
                await client.connect()

            try:
                authorized = await client.is_user_authorized()
            except (errors.SessionRevokedError, errors.AuthKeyUnregisteredError, errors.UserDeactivatedBanError) as exc:
                self.db.update_account(
                    account_name,
                    status="offline",
                    status_detail="Session tidak aktif / diblokir",
                    last_error=str(exc)[:200],
                )
                raise SessionUnavailableError(f"Session {account_name} tidak aktif: {exc}") from exc

            if not authorized:
                self.db.update_account(
                    account_name,
                    status="offline",
                    status_detail="Session logout, login ulang",
                    last_error="Session belum authorized",
                )
                raise SessionUnavailableError(f"Session {account_name} logout, silakan login ulang.")

            return client

    async def refresh_groups(self, account_name: str) -> list[tuple[int, str]]:
        client = await self.get_client(account_name)
        dialogs = await client.get_dialogs()
        groups = [(d.id, d.name or str(d.id)) for d in dialogs if d.is_group]
        self.db.replace_groups_cache(account_name, groups)
        return groups

    async def disconnect_one(self, account_name: str) -> None:
        async with self._lock_for(account_name):
            client = self._clients.pop(account_name, None)
            if client and client.is_connected():
                await client.disconnect()

    async def disconnect_all(self) -> None:
        for name in list(self._clients.keys()):
            try:
                await self.disconnect_one(name)
            except Exception:
                pass
