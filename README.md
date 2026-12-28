# Jaseb Telegram Modular

Refactor modular dari script jaseb berbasis Telethon dengan SQLite (WAL mode), `.env`, manajemen akun dinamis (tanpa `MAX_AKUN`), login akun lewat chat bot maupun CLI, multi-template pesan, timing per akun/global, cooldown persisten, dan status live non-terpotong.

## Menjalankan Lokal / VPS Ubuntu

```bash
cd jaseb
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Opsional untuk performa enkripsi lebih ringan di VPS Ubuntu:
# pip install cryptg

cp .env.example .env
nano .env   # isi API_ID, API_HASH, BOT_TOKEN, OWNER_ID
python main.py
```

Opsional cadangan login lewat CLI:
```bash
python login.py
```

## Deploy di VPS Ubuntu pakai `systemd`

Buat file `/etc/systemd/system/jaseb.service`:

```ini
[Unit]
Description=Jaseb Telegram Modular
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/jaseb
ExecStart=/home/ubuntu/jaseb/.venv/bin/python main.py
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Aktifkan:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now jaseb
sudo journalctl -u jaseb -f
```

## Catatan Migrasi Worker ke Bahasa Lebih Ringan

Karena state (`accounts`, `templates`, `group_assignments`, `send_logs`) disimpan di SQLite mode WAL (`storage/jaseb.db`), bagian **bot controller** (Python) dan **worker pengirim** bisa dipisah kapan saja:

1. **Untuk 5–30 akun di VPS Ubuntu**: Python + Telethon + `cryptg` sudah cukup ringan (umumnya puluhan MB RAM). Migrasi bahasa belum mendesak.
2. **Kalau mau migrasi worker nanti (hemat RAM/CPU ekstrem)**:
   - **Go (`gotd/td`)** — paling praktis untuk MTProto native, single binary, concurrency goroutine ringan, deploy tinggal `scp` satu file.
   - **Rust (`grammers`)** — paling hemat memori & sangat cepat, cocok kalau nanti mengelola skala jauh lebih besar, kurva belajar sedikit lebih tinggi.
   - Catatan penting: format file `.session` Telethon (SQLite) tidak langsung terbaca oleh `gotd/td` atau `grammers`, jadi saat migrasi perlu login ulang session (atau export-import auth key secara eksplisit) sementara seluruh tabel `templates`, `group_assignments`, `settings`, dan `send_logs` di `storage/jaseb.db` bisa langsung dipakai bersama.
