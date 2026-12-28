"""Interactive login flow inside the Telegram controller bot (no MAX_AKUN cap)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient, errors

from core.config import Config, SESSIONS_DIR
from storage.db import Database


@dataclass
class PendingLogin:
    step: str  # "phone" | "code" | "password"
    account_name: str
    temp_session_base: Path
    phone: str = ""
    client: TelegramClient | None = None
    phone_code_hash: str = ""


class LoginFlowManager:
    def __init__(self, cfg: Config, db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self._pending: PendingLogin | None = None

    @property
    def active(self) -> bool:
        return self._pending is not None

    @property
    def step(self) -> str | None:
        return self._pending.step if self._pending else None

    async def start(self) -> str:
        await self.cancel()
        name = self.db.next_account_name()
        temp_base = SESSIONS_DIR / f"tmp_login_{name}"
        self._cleanup_temp(temp_base)
        self._pending = PendingLogin(
            step="phone",
            account_name=name,
            temp_session_base=temp_base,
        )
        return (
            f"Tambah akun baru (`{name}`)\n\n"
            "Kirim nomor HP format internasional, contoh: `+6281234567890`.\n"
            "Pesan OTP & 2FA akan langsung dihapus dari chat setelah dibaca."
        )

    async def cancel(self) -> None:
        pending = self._pending
        self._pending = None
        if not pending:
            return
        if pending.client and pending.client.is_connected():
            try:
                await pending.client.disconnect()
            except Exception:
                pass
        self._cleanup_temp(pending.temp_session_base)

    @staticmethod
    def _cleanup_temp(base: Path) -> None:
        for ext in (".session", ".session-journal", ".session-shm", ".session-wal"):
            f = Path(str(base) + ext)
            if f.exists():
                try:
                    f.unlink()
                except OSError:
                    pass

    async def handle_input(self, raw_text: str) -> tuple[bool, str]:
        """Process next login message.

        Returns: (finished, reply_text)
        """
        p = self._pending
        if not p:
            return True, "Tidak ada sesi login yang aktif."

        text = raw_text.strip()
        if p.step == "phone":
            phone = re.sub(r"[\s\-()]", "", text)
            if not re.fullmatch(r"\+?\d{7,15}", phone):
                return False, "Format nomor tidak valid. Contoh: `+6281234567890`."
            if not phone.startswith("+"):
                phone = "+" + phone
            p.phone = phone
            client = TelegramClient(
                str(p.temp_session_base),
                self.cfg.api_id,
                self.cfg.api_hash,
            )
            await client.connect()
            p.client = client
            try:
                sent = await client.send_code_request(phone)
            except errors.FloodWaitError as e:
                await self.cancel()
                return True, f"Kena FloodWait saat minta OTP ({e.seconds} detik). Coba lagi nanti."
            except Exception as e:
                await self.cancel()
                return True, f"Gagal mengirim OTP: {e}"
            p.phone_code_hash = sent.phone_code_hash
            p.step = "code"
            return (
                False,
                "OTP terkirim. Kirim kodenya sekarang.\n"
                "Tips: boleh pisah pakai spasi (mis. `1 2 3 4 5`) supaya Telegram tidak otomatis blokir kode.",
            )

        if p.step == "code":
            code = re.sub(r"\D", "", text)
            if not code or not p.client:
                return False, "Masukkan angka kode OTP yang valid."
            try:
                await p.client.sign_in(
                    phone=p.phone,
                    code=code,
                    phone_code_hash=p.phone_code_hash,
                )
            except errors.SessionPasswordNeededError:
                p.step = "password"
                return False, "Akun ini memakai 2FA. Kirim password 2FA sekarang (akan langsung dihapus)."
            except errors.PhoneCodeInvalidError:
                return False, "Kode OTP salah. Kirim ulang kodenya."
            except errors.PhoneCodeExpiredError:
                await self.cancel()
                return True, "Kode OTP kedaluwarsa. Mulai tambah akun lagi dari menu."
            except Exception as e:
                await self.cancel()
                return True, f"Login gagal: {e}"
            return await self._finalize(p)

        if p.step == "password":
            if not p.client:
                await self.cancel()
                return True, "Sesi login hilang. Mulai ulang."
            try:
                await p.client.sign_in(password=text)
            except errors.PasswordHashInvalidError:
                return False, "Password 2FA salah. Coba kirim ulang."
            except Exception as e:
                await self.cancel()
                return True, f"Login 2FA gagal: {e}"
            return await self._finalize(p)

        await self.cancel()
        return True, "State login tidak dikenal, dibatalkan."

    async def _finalize(self, p: PendingLogin) -> tuple[bool, str]:
        assert p.client is not None
        me = await p.client.get_me()
        label = (me.first_name or p.account_name).strip()[:32]
        await p.client.disconnect()

        temp_file = Path(str(p.temp_session_base) + ".session")
        final_base = SESSIONS_DIR / p.account_name
        final_file = Path(str(final_base) + ".session")
        if temp_file.exists():
            os.replace(temp_file, final_file)
        self._cleanup_temp(p.temp_session_base)

        self.db.upsert_account(
            name=p.account_name,
            session_path=str(final_base),
            label=label,
        )
        self._pending = None
        return True, f"Akun `{p.account_name}` ({label}) berhasil ditambahkan dan siap dipakai."
