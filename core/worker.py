from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Awaitable, Callable

from telethon import errors

from core.client_pool import ClientPool, SessionUnavailableError
from core.config import Config
from core.serialization import deserialize_entities, deserialize_video_attrs
from storage.db import Database

NotifyFn = Callable[[str], Awaitable[None]]

_DEAD_SESSION_ERRORS = (
    errors.SessionRevokedError,
    errors.AuthKeyUnregisteredError,
    errors.UserDeactivatedBanError,
)


class WorkerManager:
    """Runs one asyncio worker task per account with persistent cooldowns and clean shutdown."""

    def __init__(self, cfg: Config, db: Database, pool: ClientPool, notify: NotifyFn) -> None:
        self.cfg = cfg
        self.db = db
        self.pool = pool
        self.notify = notify
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._last_error_notify: dict[str, float] = {}

    def is_running(self) -> bool:
        return any(not t.done() for t in self._tasks.values())

    def running_accounts(self) -> list[str]:
        return [name for name, t in self._tasks.items() if not t.done()]

    def is_account_running(self, name: str) -> bool:
        t = self._tasks.get(name)
        return t is not None and not t.done()

    async def start_all(self, account_names: list[str] | None = None) -> tuple[list[str], list[str]]:
        started: list[str] = []
        skipped: list[str] = []
        accounts = self.db.list_accounts()
        for acc in accounts:
            name = acc["name"]
            if account_names is not None and name not in account_names:
                continue
            if self.is_account_running(name):
                continue
            if not acc["enabled"]:
                skipped.append(f"{name} (nonaktif)")
                continue
            if not self.db.resolve_template_for_account(name):
                skipped.append(f"{name} (template belum diset)")
                continue
            if self.db.count_assigned_groups(name) == 0:
                skipped.append(f"{name} (belum ada grup)")
                continue

            self.db.update_account(name, status="sending", status_detail="Memulai worker")
            self._tasks[name] = asyncio.create_task(self._run_account(name), name=f"worker-{name}")
            started.append(name)
        return started, skipped

    async def stop_all(self) -> list[str]:
        active = [(n, t) for n, t in self._tasks.items() if not t.done()]
        for _, task in active:
            task.cancel()
        if active:
            await asyncio.gather(*(t for _, t in active), return_exceptions=True)
        return [n for n, _ in active]

    async def _throttled_notify(self, account_name: str, text: str, force: bool = False) -> None:
        now = time.time()
        last = self._last_error_notify.get(account_name, 0.0)
        if not force and (now - last) < self.cfg.error_notify_cooldown:
            return
        self._last_error_notify[account_name] = now
        try:
            await self.notify(text)
        except Exception:
            pass

    @staticmethod
    async def _sleep_until(target_ts: float, end_ts: float) -> None:
        wake = min(target_ts, end_ts)
        remaining = wake - time.time()
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def _send_template(self, client: Any, chat_id: int, tpl: dict[str, Any]) -> None:
        text = tpl.get("text") or ""
        entities = deserialize_entities(tpl.get("entities_json"))
        media_path = tpl.get("media_path")
        if media_path:
            attrs = deserialize_video_attrs(tpl.get("video_attrs_json")) or None
            await client.send_file(
                chat_id,
                media_path,
                caption=text,
                formatting_entities=entities or None,
                attributes=attrs,
                supports_streaming=(tpl.get("media_type") == "video"),
            )
        else:
            await client.send_message(
                chat_id,
                text,
                formatting_entities=entities or None,
            )

    async def _run_account(self, account_name: str) -> None:
        timing = self.db.effective_timing(account_name)
        end_ts = time.time() + timing["duration_hours"] * 3600
        total_ok = total_fail = total_skip = 0
        cycle = 0

        try:
            client = await self.pool.get_client(account_name)
            await client.get_dialogs()  # prime entity cache

            while time.time() < end_ts:
                # Respect any persisted FloodWait cooldown even across restarts
                acc = self.db.get_account(account_name) or {}
                cd_until = float(acc.get("cooldown_until") or 0)
                if cd_until > time.time():
                    wait_sec = int(cd_until - time.time())
                    self.db.update_account(
                        account_name,
                        status="cooldown",
                        status_detail=f"FloodWait tersisa ~{wait_sec} dtk",
                    )
                    await self._sleep_until(cd_until, end_ts)
                    if time.time() >= end_ts:
                        break
                    self.db.update_account(account_name, cooldown_until=0)

                groups = self.db.get_account_assignments(account_name)
                if not groups:
                    self.db.update_account(
                        account_name,
                        status="paused",
                        status_detail="Tidak ada grup yang ditugaskan",
                    )
                    await self._throttled_notify(
                        account_name,
                        f"[{account_name}] Dihentikan sementara: tidak ada grup yang ditugaskan.",
                        force=True,
                    )
                    return

                cycle += 1
                cycle_ok = cycle_fail = cycle_skip = 0

                for grp in groups:
                    if time.time() >= end_ts:
                        break

                    # Re-check timing & template each iteration so updates apply gracefully
                    timing = self.db.effective_timing(account_name)
                    tpl = self.db.resolve_template_for_account(account_name)
                    if not tpl:
                        raise RuntimeError("Template pesan dihapus saat worker berjalan.")

                    chat_id = int(grp["chat_id"])
                    title = grp["title"]
                    # Ensure group was not transferred or unassigned mid-cycle
                    current_assign = self.db.get_all_assignments_map().get(chat_id)
                    if not current_assign or current_assign["account_name"] != account_name:
                        continue
                    next_allowed = float(current_assign.get("next_allowed_at") or 0)
                    if next_allowed > time.time():
                        cycle_skip += 1
                        total_skip += 1
                        continue

                    self.db.update_account(
                        account_name,
                        status="sending",
                        status_detail=f"Siklus #{cycle} | kirim: {title[:28]}",
                    )

                    sent = False
                    retried_after_flood = False
                    while not sent and time.time() < end_ts:
                        try:
                            await self._send_template(client, chat_id, tpl)
                            sent = True
                            cycle_ok += 1
                            total_ok += 1
                            self.db.log_send(account_name, chat_id, "ok", title)
                        except errors.SlowModeWaitError as e:
                            until = time.time() + max(1, e.seconds) + 5
                            self.db.set_group_cooldown(chat_id, until)
                            self.db.log_send(account_name, chat_id, "slowmode", f"{e.seconds}s - {title}")
                            cycle_skip += 1
                            total_skip += 1
                            break
                        except errors.FloodWaitError as e:
                            wait_sec = int(e.seconds) + 10
                            until = time.time() + wait_sec
                            self.db.update_account(
                                account_name,
                                status="cooldown",
                                status_detail=f"FloodWait {wait_sec} dtk",
                                cooldown_until=until,
                                last_error=f"FloodWait {e.seconds}s",
                            )
                            self.db.log_send(account_name, chat_id, "flood", f"{e.seconds}s - {title}")
                            await self._throttled_notify(
                                account_name,
                                f"[{account_name}] Kena FloodWait {e.seconds} dtk. "
                                "Worker masuk cooldown persisten dan akan lanjut otomatis.",
                            )
                            await self._sleep_until(until, end_ts)
                            self.db.update_account(account_name, cooldown_until=0)
                            if retried_after_flood or time.time() >= end_ts:
                                cycle_skip += 1
                                total_skip += 1
                                break
                            retried_after_flood = True
                        except errors.PeerFloodError as e:
                            self.db.update_account(
                                account_name,
                                status="paused",
                                status_detail="PeerFloodError (dibatasi Telegram)",
                                last_error=str(e)[:200],
                            )
                            self.db.log_send(account_name, chat_id, "fail", f"PeerFloodError - {title}")
                            await self._throttled_notify(
                                account_name,
                                f"[{account_name}] Dipause otomatis: kena PeerFloodError (pembatasan spam Telegram). "
                                "Cek akun di @SpamBot sebelum dijalankan lagi.",
                                force=True,
                            )
                            return
                        except _DEAD_SESSION_ERRORS as e:
                            self.db.update_account(
                                account_name,
                                status="offline",
                                status_detail="Session tidak aktif / diblokir",
                                last_error=str(e)[:200],
                            )
                            self.db.log_send(account_name, chat_id, "fail", f"Session mati: {e}")
                            await self._throttled_notify(
                                account_name,
                                f"[{account_name}] Offline: session tidak aktif ({e}). Login ulang dari menu Akun.",
                                force=True,
                            )
                            return
                        except Exception as e:
                            cycle_fail += 1
                            total_fail += 1
                            err_msg = str(e)[:200]
                            self.db.update_account(account_name, last_error=err_msg)
                            self.db.log_send(account_name, chat_id, "fail", f"{title}: {err_msg}")
                            await self._throttled_notify(
                                account_name,
                                f"[{account_name}] Gagal kirim ke {title}: {err_msg}",
                            )
                            break

                    if time.time() < end_ts:
                        delay_sec = random.randint(timing["delay_min"], timing["delay_max"])
                        await self._sleep_until(time.time() + delay_sec, end_ts)

                # Cycle summary notification (compact, avoids per-error spam)
                await self._throttled_notify(
                    account_name,
                    f"[{account_name}] Siklus #{cycle} selesai: "
                    f"sukses {cycle_ok}, skip {cycle_skip}, gagal {cycle_fail}.",
                    force=True,
                )

                if time.time() < end_ts:
                    gap_min = timing["cycle_gap_min"]
                    wake_ts = time.time() + gap_min * 60
                    self.db.update_account(
                        account_name,
                        status="sleeping",
                        status_detail=f"Jeda siklus {gap_min} mnt (setelah #{cycle})",
                    )
                    await self._sleep_until(wake_ts, end_ts)

            self.db.update_account(
                account_name,
                status="idle",
                status_detail=f"Selesai | ok {total_ok}, skip {total_skip}, gagal {total_fail}",
            )
            await self._throttled_notify(
                account_name,
                f"[{account_name}] Durasi habis. Total: sukses {total_ok}, skip {total_skip}, gagal {total_fail}.",
                force=True,
            )
        except asyncio.CancelledError:
            self.db.update_account(
                account_name,
                status="idle",
                status_detail=f"Dihentikan | ok {total_ok}, skip {total_skip}, gagal {total_fail}",
            )
            raise
        except SessionUnavailableError as e:
            self.db.update_account(
                account_name,
                status="offline",
                status_detail="Session tidak aktif",
                last_error=str(e)[:200],
            )
            await self._throttled_notify(account_name, f"[{account_name}] Offline: {e}", force=True)
        except Exception as e:
            self.db.update_account(
                account_name,
                status="paused",
                status_detail=f"Error: {str(e)[:80]}",
                last_error=str(e)[:200],
            )
            await self._throttled_notify(
                account_name,
                f"[{account_name}] Worker berhenti karena error: {e}",
                force=True,
            )
