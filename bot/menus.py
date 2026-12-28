from __future__ import annotations

import time
from typing import Any

from telethon import Button

from core.worker import WorkerManager
from storage.db import Database

GLOBAL_KEY = "__g__"
GROUPS_PER_PAGE = 10
STATUS_PER_PAGE = 10


def back_to_menu_row() -> list[Any]:
    return [Button.inline("⬅️ Menu", b"m")]


def main_menu() -> list[list[Any]]:
    return [
        [Button.inline("👤 Akun", b"ac"), Button.inline("👥 Grup", b"ga")],
        [Button.inline("📝 Template", b"tp"), Button.inline("⏱ Timing Global", f"am:{GLOBAL_KEY}".encode())],
        [Button.inline("📊 Status", b"st"), Button.inline("▶️ Mulai", b"run")],
        [Button.inline("⏹ Stop", b"stop")],
    ]


def format_summary(db: Database, workers: WorkerManager) -> str:
    accounts = db.list_accounts()
    enabled = sum(1 for a in accounts if a["enabled"])
    templates = db.list_templates()
    g_tpl_id = db.get_setting("global_template_id", "")
    g_tpl_name = "belum diset"
    if g_tpl_id.isdigit():
        tpl = db.get_template(int(g_tpl_id))
        if tpl:
            g_tpl_name = tpl["name"]

    t = db.get_global_timing()
    d_text = f"{t['delay_min']} dtk" if t["delay_min"] == t["delay_max"] else f"{t['delay_min']}-{t['delay_max']} dtk"
    running = workers.running_accounts()

    return (
        "Panel Jaseb Modular\n"
        f"• Akun: {enabled} aktif / {len(accounts)} total\n"
        f"• Worker jalan: {len(running)} akun\n"
        f"• Template: {len(templates)} (global: {g_tpl_name})\n"
        f"• Default delay: {d_text}\n"
        f"• Default jeda siklus: {t['cycle_gap_min']} mnt\n"
        f"• Default durasi: {t['duration_hours']} jam"
    )


def format_status(db: Database, workers: WorkerManager, page: int = 0) -> str:
    text, _ = format_status_page(db, workers, page=page)
    return text


def format_status_page(
    db: Database, workers: WorkerManager, page: int = 0
) -> tuple[str, list[list[Any]]]:
    accounts = db.list_accounts()
    if not accounts:
        return "Status Akun\n\nBelum ada akun terdaftar.", status_menu(0, 0)

    total = len(accounts)
    max_page = max(0, (total - 1) // STATUS_PER_PAGE)
    page = max(0, min(page, max_page))
    slice_accs = accounts[page * STATUS_PER_PAGE : (page + 1) * STATUS_PER_PAGE]

    now = time.time()
    since_24h = now - 86400
    icons = {
        "sending": "🟢",
        "sleeping": "💤",
        "cooldown": "⏳",
        "paused": "⏸",
        "offline": "🔴",
        "idle": "⚪",
    }
    header = f"Status Live Akun (hal {page + 1}/{max_page + 1}, {total} akun — 24 jam):"
    lines = [header]
    for acc in slice_accs:
        name = acc["name"]
        label = acc["label"] or name
        status = acc["status"]
        detail = acc["status_detail"] or "-"
        icon = icons.get(status, "⚪")
        if status == "cooldown" and acc["cooldown_until"] > now:
            rem = int(acc["cooldown_until"] - now)
            detail = f"FloodWait tersisa {rem} dtk"
        cnt = db.recent_counts(name, since_24h)
        ok = cnt.get("ok", 0)
        fail = cnt.get("fail", 0)
        skip = cnt.get("slowmode", 0) + cnt.get("flood", 0)
        active_flag = "" if acc["enabled"] else " [nonaktif]"
        run_flag = " [RUN]" if workers.is_account_running(name) else ""
        n_grp = db.count_assigned_groups(name)
        lines.append(
            f"\n{icon} {name} ({label}){active_flag}{run_flag}\n"
            f"   Fase: {status} — {detail}\n"
            f"   Grup: {n_grp} | 24j: ok {ok}, skip/limit {skip}, gagal {fail}"
        )
    return "\n".join(lines), status_menu(page, max_page)


def status_menu(page: int = 0, max_page: int = 0) -> list[list[Any]]:
    rows: list[list[Any]] = []
    if max_page > 0:
        nav: list[Any] = []
        if page > 0:
            nav.append(Button.inline("◀️", f"st:{page - 1}".encode()))
        nav.append(Button.inline(f"{page + 1}/{max_page + 1}", f"st:{page}".encode()))
        if page < max_page:
            nav.append(Button.inline("▶️", f"st:{page + 1}".encode()))
        rows.append(nav)
    rows.append([Button.inline("🔄 Refresh Status", f"st:{page}".encode())])
    rows.append(back_to_menu_row())
    return rows


def accounts_menu(db: Database) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for acc in db.list_accounts():
        flag = "✅" if acc["enabled"] else "🚫"
        label = acc["label"] or acc["name"]
        text = f"{flag} {acc['name']} ({label}) • {db.count_assigned_groups(acc['name'])} grup"
        rows.append([Button.inline(text[:50], f"ad:{acc['name']}".encode())])
    rows.append([Button.inline("➕ Tambah Akun Baru", b"ac_add")])
    rows.append(back_to_menu_row())
    return rows


def account_detail_text(db: Database, name: str) -> str:
    acc = db.get_account(name)
    if not acc:
        return "Akun tidak ditemukan."
    t = db.effective_timing(name)
    has_override = any(
        acc.get(k) is not None for k in ("delay_min", "delay_max", "cycle_gap_min", "duration_hours")
    )
    tpl = db.resolve_template_for_account(name)
    tpl_source = "khusus akun" if acc.get("template_id") else "global"
    tpl_name = f"{tpl['name']} ({tpl_source})" if tpl else "belum ada"
    return (
        f"Detail {name}\n"
        f"• Label: {acc['label'] or name}\n"
        f"• Status: {'Aktif' if acc['enabled'] else 'Nonaktif'} ({acc['status']})\n"
        f"• Grup ditugaskan: {db.count_assigned_groups(name)}\n"
        f"• Template: {tpl_name}\n"
        f"• Timing ({'custom akun' if has_override else 'ikut global'}): "
        f"delay {t['delay_min']}-{t['delay_max']} dtk, jeda {t['cycle_gap_min']} mnt, durasi {t['duration_hours']} jam\n"
        f"• Last error: {acc['last_error'] or '-'}"
    )


def account_detail_menu(db: Database, name: str) -> list[list[Any]]:
    acc = db.get_account(name)
    if not acc:
        return [back_to_menu_row()]
    toggle_label = "🚫 Nonaktifkan" if acc["enabled"] else "✅ Aktifkan"
    return [
        [Button.inline(toggle_label, f"at:{name}".encode()), Button.inline("✏️ Ubah Label", f"al:{name}".encode())],
        [Button.inline("📝 Pilih Template", f"ap:{name}".encode()), Button.inline("⏱ Timing Akun", f"am:{name}".encode())],
        [Button.inline("👥 Kelola Grup", f"g:{name}:0".encode())],
        [Button.inline("🗑 Hapus Akun", f"ad_del:{name}".encode()), Button.inline("⬅️ Akun", b"ac")],
    ]


def group_accounts_menu(db: Database) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for acc in db.list_accounts():
        cnt = db.count_assigned_groups(acc["name"])
        label = acc["label"] or acc["name"]
        rows.append([Button.inline(f"{acc['name']} ({label}) — {cnt} grup"[:50], f"g:{acc['name']}:0".encode())])
    rows.append(back_to_menu_row())
    return rows


def group_page_menu(
    db: Database, account_name: str, page: int
) -> tuple[str, list[list[Any]]]:
    cached = db.get_groups_cache(account_name)
    assigned_ids = db.get_account_assigned_ids(account_name)
    total = len(cached)
    max_page = max(0, (total - 1) // GROUPS_PER_PAGE) if total else 0
    page = max(0, min(page, max_page))
    slice_rows = cached[page * GROUPS_PER_PAGE : (page + 1) * GROUPS_PER_PAGE]

    rows: list[list[Any]] = []
    for g in slice_rows:
        cid = int(g["chat_id"])
        title = g["title"]
        if cid in assigned_ids:
            btn_text = f"✅ {title[:36]}"
        else:
            btn_text = f"▫️ {title[:36]}"
        rows.append([Button.inline(btn_text, f"gt:{account_name}:{page}:{cid}".encode())])

    nav: list[Any] = []
    if page > 0:
        nav.append(Button.inline("◀️", f"g:{account_name}:{page - 1}".encode()))
    if total > 0:
        nav.append(Button.inline(f"{page + 1}/{max_page + 1}", f"g:{account_name}:{page}".encode()))
    if page < max_page:
        nav.append(Button.inline("▶️", f"g:{account_name}:{page + 1}".encode()))
    if nav:
        rows.append(nav)

    rows.append([Button.inline("🔄 Refresh Cache Grup", f"gr:{account_name}".encode())])
    rows.append([Button.inline("⬅️ Pilih Akun", b"ga"), Button.inline("⬅️ Menu", b"m")])

    text = (
        f"Grup {account_name} (hal {page + 1}/{max_page + 1}, total {total} grup di cache)\n"
        "✅ aktif di akun ini | ▫️ belum dipilih"
    )
    return text, rows


def templates_menu(db: Database) -> list[list[Any]]:
    g_id = db.get_setting("global_template_id", "")
    rows: list[list[Any]] = []
    for tpl in db.list_templates():
        star = "⭐ " if str(tpl["id"]) == g_id else ""
        tag = f"[{tpl['media_type']}]" if tpl["media_type"] else "[teks]"
        rows.append([Button.inline(f"{star}{tpl['name']} {tag}"[:48], f"tp_v:{tpl['id']}".encode())])
    rows.append([Button.inline("➕ Tambah Template", b"tp_add")])
    rows.append(back_to_menu_row())
    return rows


def template_detail_menu(tid: int, is_global: bool) -> list[list[Any]]:
    rows: list[list[Any]] = []
    if not is_global:
        rows.append([Button.inline("⭐ Jadikan Template Global", f"tp_g:{tid}".encode())])
    rows.append([Button.inline("🗑 Hapus Template", f"tp_d:{tid}".encode()), Button.inline("⬅️ Template", b"tp")])
    return rows


def timing_root_menu(target: str) -> list[list[Any]]:
    rows = [
        [Button.inline("⏱ Delay antar grup", f"amt:{target}:d".encode())],
        [Button.inline("🔁 Jeda antar siklus", f"amt:{target}:j".encode())],
        [Button.inline("⌛ Durasi operasi", f"amt:{target}:u".encode())],
    ]
    if target != GLOBAL_KEY:
        rows.append([Button.inline("↩️ Reset ke Default Global", f"amr:{target}".encode())])
        rows.append([Button.inline("⬅️ Akun", f"ad:{target}".encode())])
    else:
        rows.append(back_to_menu_row())
    return rows


def timing_field_menu(target: str, field: str) -> tuple[str, list[list[Any]]]:
    if field == "d":
        label = "Delay antar grup (min 60 dtk)"
        presets = [
            ("Fix 60 dtk", "60-60"),
            ("Fix 120 dtk", "120-120"),
            ("Acak 90-150 dtk", "90-150"),
            ("Acak 180-300 dtk", "180-300"),
        ]
    elif field == "j":
        label = "Jeda antar siklus (min 30 mnt)"
        presets = [("30 mnt", "30"), ("60 mnt", "60"), ("120 mnt", "120"), ("180 mnt", "180")]
    else:
        label = "Durasi operasi (jam)"
        presets = [("1 jam", "1"), ("3 jam", "3"), ("6 jam", "6"), ("12 jam", "12"), ("24 jam", "24")]

    rows = [[Button.inline(txt, f"ams:{target}:{field}:{val}".encode())] for txt, val in presets]
    rows.append([Button.inline("⌨️ Input Angka Kustom", f"amc:{target}:{field}".encode())])
    rows.append([Button.inline("⬅️ Kembali", f"am:{target}".encode())])
    scope = "Global" if target == GLOBAL_KEY else target
    return f"Atur {label} — {scope}:", rows
