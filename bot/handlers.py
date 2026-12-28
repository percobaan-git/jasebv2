from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from telethon import Button, TelegramClient, errors, events

from bot import menus
from core.client_pool import ClientPool
from core.config import (
    Config,
    MAX_DURATION_HOURS,
    MEDIA_DIR,
    MIN_CYCLE_GAP_MINUTES,
    MIN_DELAY_SECONDS,
)
from core.login_flow import LoginFlowManager
from core.serialization import has_custom_emoji, serialize_entities, serialize_video_attrs
from core.worker import WorkerManager
from storage.db import Database


@dataclass
class PendingPrompt:
    kind: str  # "tpl_name" | "tpl_msg" | "acc_label" | "timing"
    meta: dict[str, Any]


async def _safe_edit(event: Any, text: str, buttons: list[list[Any]] | None = None) -> None:
    try:
        await event.edit(text, buttons=buttons)
    except errors.MessageNotModifiedError:
        pass


def register_handlers(
    bot: TelegramClient,
    cfg: Config,
    db: Database,
    pool: ClientPool,
    workers: WorkerManager,
    login_flow: LoginFlowManager,
) -> None:
    state: dict[str, PendingPrompt | None] = {"prompt": None}

    async def clear_flows() -> None:
        state["prompt"] = None
        if login_flow.active:
            await login_flow.cancel()

    @bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
    async def on_message(event: Any) -> None:
        if event.sender_id != cfg.owner_id:
            return
        text = (event.raw_text or "").strip()

        if text in ("/start", "/menu", "📋 Menu"):
            await clear_flows()
            if text == "/start":
                await event.respond("Bot siap.", buttons=Button.text("📋 Menu", resize=True))
            await event.respond(menus.format_summary(db, workers), buttons=menus.main_menu())
            return

        if text == "/cancel":
            await clear_flows()
            await event.respond("Dibatalkan.", buttons=menus.main_menu())
            return

        # 1) Interactive login flow (auto-deletes sensitive OTP / 2FA messages)
        if login_flow.active:
            current_step = login_flow.step
            if current_step in ("code", "password"):
                try:
                    await event.delete()
                except Exception:
                    pass
            finished, reply = await login_flow.handle_input(text)
            if finished:
                await event.respond(reply, buttons=menus.accounts_menu(db))
            else:
                await event.respond(reply, buttons=[[Button.inline("❌ Batal", b"cx")]])
            return

        # 2) Other pending text/media prompts
        prompt = state["prompt"]
        if not prompt:
            return

        if prompt.kind == "acc_label":
            name = prompt.meta["name"]
            new_label = text[:32].strip()
            if not new_label:
                await event.respond("Label tidak boleh kosong.")
                return
            db.update_account(name, label=new_label)
            state["prompt"] = None
            await event.respond(
                menus.account_detail_text(db, name),
                buttons=menus.account_detail_menu(db, name),
            )
            return

        if prompt.kind == "tpl_name":
            tpl_name = text[:40].strip()
            if not tpl_name:
                await event.respond("Nama template tidak boleh kosong.")
                return
            state["prompt"] = PendingPrompt(kind="tpl_msg", meta={"name": tpl_name})
            await event.respond(
                f"Nama template: {tpl_name}\nSekarang kirim/forward pesan teks, foto, atau video.",
                buttons=[[Button.inline("❌ Batal", b"cx")]],
            )
            return

        if prompt.kind == "tpl_msg":
            msg = event.message
            media = None if msg.web_preview else msg.media
            if msg.grouped_id:
                await event.respond("Album belum didukung. Kirim satu foto atau video.")
                return
            if media and not (msg.photo or msg.video):
                await event.respond("Saat ini hanya mendukung teks, foto, atau video.")
                return

            media_path: str | None = None
            media_type: str | None = None
            video_attrs: list[dict[str, Any]] | None = None
            if media:
                ext = (msg.file.ext if msg.file and msg.file.ext else ".bin")
                filename = f"tpl_{uuid.uuid4().hex[:12]}{ext}"
                target = MEDIA_DIR / filename
                downloaded = await msg.download_media(str(target))
                media_path = str(downloaded) if downloaded else None
                if msg.video:
                    media_type = "video"
                    video_attrs = serialize_video_attrs(getattr(msg.video, "attributes", None))
                else:
                    media_type = "photo"

            entities = serialize_entities(msg.entities)
            tid = db.create_template(
                name=prompt.meta["name"],
                text=msg.message or "",
                entities=entities,
                media_path=media_path,
                media_type=media_type,
                video_attrs=video_attrs,
            )
            if not db.get_setting("global_template_id", ""):
                db.set_setting("global_template_id", str(tid))

            state["prompt"] = None
            note = ""
            if has_custom_emoji(msg.entities):
                note = "\nCatatan: ada emoji premium (akun pengirim perlu Premium)."
            await event.respond(
                f"Template #{tid} ({prompt.meta['name']}) tersimpan.{note}",
                buttons=menus.templates_menu(db),
            )
            return

        if prompt.kind == "timing":
            target = prompt.meta["target"]
            field = prompt.meta["field"]
            try:
                if field == "d":
                    nums = [int(x) for x in re.findall(r"\d+", text)]
                    if len(nums) == 1:
                        d_min = d_max = nums[0]
                    elif len(nums) >= 2:
                        d_min, d_max = sorted((nums[0], nums[1]))
                    else:
                        raise ValueError("Masukkan angka detik, contoh: `90` atau `90-150`.")
                    if d_min < MIN_DELAY_SECONDS:
                        raise ValueError(f"Delay minimal {MIN_DELAY_SECONDS} detik.")
                    if target == menus.GLOBAL_KEY:
                        db.set_setting("delay_min", d_min)
                        db.set_setting("delay_max", d_max)
                    else:
                        db.update_account(target, delay_min=d_min, delay_max=d_max)
                elif field == "j":
                    val = int(re.findall(r"\d+", text)[0])
                    if val < MIN_CYCLE_GAP_MINUTES:
                        raise ValueError(f"Jeda siklus minimal {MIN_CYCLE_GAP_MINUTES} menit.")
                    if target == menus.GLOBAL_KEY:
                        db.set_setting("cycle_gap_min", val)
                    else:
                        db.update_account(target, cycle_gap_min=val)
                else:
                    val = int(re.findall(r"\d+", text)[0])
                    if val < 1 or val > MAX_DURATION_HOURS:
                        raise ValueError(f"Durasi harus antara 1 sampai {MAX_DURATION_HOURS} jam.")
                    if target == menus.GLOBAL_KEY:
                        db.set_setting("duration_hours", val)
                    else:
                        db.update_account(target, duration_hours=val)
            except (ValueError, IndexError) as exc:
                await event.respond(f"Input belum valid: {exc}")
                return

            state["prompt"] = None
            scope = "Default Global" if target == menus.GLOBAL_KEY else f"Akun {target}"
            await event.respond(
                f"Pengaturan {scope} disimpan.",
                buttons=menus.timing_root_menu(target),
            )

    @bot.on(events.CallbackQuery)
    async def on_callback(event: Any) -> None:
        if event.sender_id != cfg.owner_id:
            return
        data = event.data.decode("utf-8", errors="replace")
        parts = data.split(":")
        cmd = parts[0]

        if cmd == "cx":
            await clear_flows()
            await _safe_edit(event, menus.format_summary(db, workers), menus.main_menu())
            return

        if cmd == "m":
            await clear_flows()
            await _safe_edit(event, menus.format_summary(db, workers), menus.main_menu())
            return

        # ---------- Accounts ----------
        if cmd == "ac":
            await clear_flows()
            await _safe_edit(event, "Daftar Akun (tanpa batas MAX_AKUN):", menus.accounts_menu(db))
            return

        if cmd == "ac_add":
            await clear_flows()
            msg = await login_flow.start()
            await _safe_edit(event, msg, [[Button.inline("❌ Batal", b"cx")]])
            return

        if cmd == "ad":
            name = parts[1]
            await _safe_edit(event, menus.account_detail_text(db, name), menus.account_detail_menu(db, name))
            return

        if cmd == "at":
            name = parts[1]
            acc = db.get_account(name)
            if not acc:
                await event.answer("Akun tidak ditemukan.", alert=True)
                return
            db.update_account(name, enabled=0 if acc["enabled"] else 1)
            await _safe_edit(event, menus.account_detail_text(db, name), menus.account_detail_menu(db, name))
            return

        if cmd == "al":
            name = parts[1]
            state["prompt"] = PendingPrompt(kind="acc_label", meta={"name": name})
            await _safe_edit(
                event,
                f"Kirim label baru untuk `{name}` (maks 32 karakter):",
                [[Button.inline("❌ Batal", b"cx")]],
            )
            return

        if cmd == "ap":
            name = parts[1]
            rows = [[Button.inline("⭐ Pakai Template Global", f"aps:{name}:0".encode())]]
            for tpl in db.list_templates():
                rows.append([Button.inline(tpl["name"][:44], f"aps:{name}:{tpl['id']}".encode())])
            rows.append([Button.inline("⬅️ Akun", f"ad:{name}".encode())])
            await _safe_edit(event, f"Pilih template untuk {name}:", rows)
            return

        if cmd == "aps":
            name, tid = parts[1], int(parts[2])
            db.update_account(name, template_id=None if tid == 0 else tid)
            await _safe_edit(event, menus.account_detail_text(db, name), menus.account_detail_menu(db, name))
            return

        if cmd == "ad_del":
            name = parts[1]
            if workers.is_account_running(name):
                await event.answer("Stop worker dulu sebelum hapus akun.", alert=True)
                return
            await _safe_edit(
                event,
                f"Yakin hapus `{name}` dari daftar? (File session tidak dihapus otomatis kecuali manual.)",
                [
                    [Button.inline("🗑 Ya, Hapus", f"ad_dely:{name}".encode())],
                    [Button.inline("⬅️ Batal", f"ad:{name}".encode())],
                ],
            )
            return

        if cmd == "ad_dely":
            name = parts[1]
            await pool.disconnect_one(name)
            db.delete_account(name)
            await _safe_edit(event, "Akun dihapus dari DB.", menus.accounts_menu(db))
            return

        # ---------- Groups (pagination 10 + refresh + safe transfer) ----------
        if cmd == "ga":
            await _safe_edit(event, "Pilih akun untuk kelola grup:", menus.group_accounts_menu(db))
            return

        if cmd == "gr":
            name = parts[1]
            await event.answer("Memuat daftar grup dari Telegram...")
            try:
                await pool.refresh_groups(name)
            except Exception as exc:
                await _safe_edit(event, f"Gagal refresh grup {name}: {exc}", [menus.back_to_menu_row()])
                return
            text, rows = menus.group_page_menu(db, name, 0)
            await _safe_edit(event, text, rows)
            return

        if cmd == "g":
            name, page = parts[1], int(parts[2])
            if not db.get_groups_cache(name):
                await event.answer("Mengambil daftar grup...")
                try:
                    await pool.refresh_groups(name)
                except Exception as exc:
                    await _safe_edit(event, f"Gagal memuat grup {name}: {exc}", [menus.back_to_menu_row()])
                    return
            text, rows = menus.group_page_menu(db, name, page)
            await _safe_edit(event, text, rows)
            return

        if cmd == "gt":
            name, page, chat_id = parts[1], int(parts[2]), int(parts[3])
            cached_map = {int(g["chat_id"]): g["title"] for g in db.get_groups_cache(name)}
            title = cached_map.get(chat_id)
            if not title:
                await event.answer("Cache grup lama, tekan Refresh.", alert=True)
                return

            assign = db.get_all_assignments_map().get(chat_id)
            if assign and assign["account_name"] == name:
                db.unassign_group(name, chat_id)
            elif assign:
                other = assign["account_name"]
                await _safe_edit(
                    event,
                    f"Grup `{title}` saat ini ditugaskan ke `{other}`.\n\n"
                    f"Aturan 1 grup = 1 akun mencegah kiriman ganda. Mau pindahkan grup ini dari `{other}` ke `{name}`?",
                    [
                        [Button.inline(f"🔁 Pindahkan ke {name}", f"gx:{name}:{page}:{chat_id}".encode())],
                        [Button.inline("⬅️ Batal", f"g:{name}:{page}".encode())],
                    ],
                )
                return
            else:
                db.assign_group(name, chat_id, title, transfer=False)

            text, rows = menus.group_page_menu(db, name, page)
            await _safe_edit(event, text, rows)
            return

        if cmd == "gx":
            name, page, chat_id = parts[1], int(parts[2]), int(parts[3])
            cached_map = {int(g["chat_id"]): g["title"] for g in db.get_groups_cache(name)}
            title = cached_map.get(chat_id, str(chat_id))
            res = db.assign_group(name, chat_id, title, transfer=True)
            await event.answer(
                f"Dipindahkan ke {name}." if res == "transferred" else f"Ditugaskan ke {name}."
            )
            text, rows = menus.group_page_menu(db, name, page)
            await _safe_edit(event, text, rows)
            return

        # ---------- Templates ----------
        if cmd == "tp":
            await clear_flows()
            await _safe_edit(event, "Daftar Template Pesan:", menus.templates_menu(db))
            return

        if cmd == "tp_add":
            await clear_flows()
            state["prompt"] = PendingPrompt(kind="tpl_name", meta={})
            await _safe_edit(
                event,
                "Kirim nama template baru (contoh: `Promo Pagi`):",
                [[Button.inline("❌ Batal", b"cx")]],
            )
            return

        if cmd == "tp_v":
            tid = int(parts[1])
            tpl = db.get_template(tid)
            if not tpl:
                await event.answer("Template tidak ditemukan.", alert=True)
                return
            is_global = db.get_setting("global_template_id", "") == str(tid)
            preview = (tpl["text"] or "(tanpa teks)")[:250]
            media_info = tpl["media_type"] or "tidak ada"
            info = (
                f"Template #{tid}: {tpl['name']}\n"
                f"• Global: {'Ya' if is_global else 'Tidak'}\n"
                f"• Media: {media_info}\n"
                f"• Teks:\n{preview}"
            )
            await _safe_edit(event, info, menus.template_detail_menu(tid, is_global))
            return

        if cmd == "tp_g":
            tid = int(parts[1])
            db.set_setting("global_template_id", str(tid))
            await event.answer("Dijadikan template global.")
            await _safe_edit(event, "Daftar Template Pesan:", menus.templates_menu(db))
            return

        if cmd == "tp_d":
            tid = int(parts[1])
            tpl = db.delete_template(tid)
            if tpl and tpl.get("media_path"):
                p = Path(tpl["media_path"])
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            await event.answer("Template dihapus.")
            await _safe_edit(event, "Daftar Template Pesan:", menus.templates_menu(db))
            return

        # ---------- Timing ----------
        if cmd == "am":
            target = parts[1]
            if target == menus.GLOBAL_KEY:
                t = db.get_global_timing()
                txt = (
                    "Timing Default Global\n"
                    f"• Delay: {t['delay_min']}-{t['delay_max']} dtk\n"
                    f"• Jeda siklus: {t['cycle_gap_min']} mnt\n"
                    f"• Durasi: {t['duration_hours']} jam"
                )
            else:
                t = db.effective_timing(target)
                txt = (
                    f"Timing Akun {target}\n"
                    f"• Delay: {t['delay_min']}-{t['delay_max']} dtk\n"
                    f"• Jeda siklus: {t['cycle_gap_min']} mnt\n"
                    f"• Durasi: {t['duration_hours']} jam"
                )
            await _safe_edit(event, txt, menus.timing_root_menu(target))
            return

        if cmd == "amt":
            target, field = parts[1], parts[2]
            txt, rows = menus.timing_field_menu(target, field)
            await _safe_edit(event, txt, rows)
            return

        if cmd == "ams":
            target, field, val = parts[1], parts[2], parts[3]
            if field == "d":
                d_min, d_max = map(int, val.split("-"))
                if target == menus.GLOBAL_KEY:
                    db.set_setting("delay_min", d_min)
                    db.set_setting("delay_max", d_max)
                else:
                    db.update_account(target, delay_min=d_min, delay_max=d_max)
            elif field == "j":
                gap = int(val)
                if target == menus.GLOBAL_KEY:
                    db.set_setting("cycle_gap_min", gap)
                else:
                    db.update_account(target, cycle_gap_min=gap)
            else:
                dur = int(val)
                if target == menus.GLOBAL_KEY:
                    db.set_setting("duration_hours", dur)
                else:
                    db.update_account(target, duration_hours=dur)
            await event.answer("Tersimpan.")
            await _safe_edit(event, f"Timing {'Global' if target == menus.GLOBAL_KEY else target} diperbarui.", menus.timing_root_menu(target))
            return

        if cmd == "amc":
            target, field = parts[1], parts[2]
            state["prompt"] = PendingPrompt(kind="timing", meta={"target": target, "field": field})
            hint = {
                "d": f"Kirim delay dalam detik (min {MIN_DELAY_SECONDS}). Contoh: `90` atau `90-150`.",
                "j": f"Kirim jeda siklus dalam menit (min {MIN_CYCLE_GAP_MINUTES}). Contoh: `45`.",
                "u": f"Kirim durasi operasi dalam jam (1-{MAX_DURATION_HOURS}). Contoh: `6`.",
            }[field]
            await _safe_edit(event, hint, [[Button.inline("❌ Batal", b"cx")]])
            return

        if cmd == "amr":
            target = parts[1]
            db.update_account(
                target,
                delay_min=None,
                delay_max=None,
                cycle_gap_min=None,
                duration_hours=None,
            )
            await event.answer("Reset ke default global.")
            await _safe_edit(event, menus.account_detail_text(db, target), menus.account_detail_menu(db, target))
            return

        # ---------- Status / Run / Stop ----------
        if cmd == "st":
            await _safe_edit(event, menus.format_status(db, workers), menus.status_menu())
            return

        if cmd == "run":
            started, skipped = await workers.start_all()
            if not started:
                detail = "\n".join(f"• {s}" for s in skipped) or "Belum ada akun siap."
                await _safe_edit(event, f"Tidak ada worker yang dimulai:\n{detail}", menus.main_menu())
                return
            msg = f"Mulai {len(started)} worker: {', '.join(started)}."
            if skipped:
                msg += "\nDilewati: " + ", ".join(skipped)
            await _safe_edit(event, msg, menus.main_menu())
            return

        if cmd == "stop":
            stopped = await workers.stop_all()
            text = f"Dihentikan ({len(stopped)} worker): {', '.join(stopped)}" if stopped else "Tidak ada worker yang berjalan."
            await _safe_edit(event, text, menus.main_menu())
            return
