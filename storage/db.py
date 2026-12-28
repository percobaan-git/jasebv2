from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.config import Config, DB_PATH, SESSIONS_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    entities_json TEXT NOT NULL DEFAULT '[]',
    media_path TEXT,
    media_type TEXT,
    video_attrs_json TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    name TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    session_path TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'idle',
    status_detail TEXT NOT NULL DEFAULT '',
    cooldown_until REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    template_id INTEGER REFERENCES templates(id) ON DELETE SET NULL,
    delay_min INTEGER,
    delay_max INTEGER,
    cycle_gap_min INTEGER,
    duration_hours INTEGER,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS groups_cache (
    account_name TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account_name, chat_id)
);

CREATE TABLE IF NOT EXISTS group_assignments (
    account_name TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    next_allowed_at REAL NOT NULL DEFAULT 0,
    assigned_at REAL NOT NULL,
    PRIMARY KEY (account_name, chat_id)
);

CREATE TABLE IF NOT EXISTS send_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_group_assign_acc ON group_assignments(account_name);
CREATE INDEX IF NOT EXISTS idx_send_logs_acc_time ON send_logs(account_name, created_at);
"""


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _natural_sort_key(text: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


class Database:
    """Thread-safe SQLite wrapper (WAL mode) for bot + workers."""

    def __init__(self, path: Path = DB_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(SCHEMA)
            self._migrate_group_assignments()
            self._conn.commit()

    def _migrate_group_assignments(self) -> None:
        """Migrate legacy single-column PK (chat_id) to composite PK (account_name, chat_id)."""
        cols = self._conn.execute("PRAGMA table_info(group_assignments)").fetchall()
        pk_cols = [c["name"] for c in sorted(cols, key=lambda r: r["pk"]) if c["pk"] > 0]
        if pk_cols == ["account_name", "chat_id"]:
            return
        self._conn.executescript(
            """
            CREATE TABLE group_assignments_new (
                account_name TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                next_allowed_at REAL NOT NULL DEFAULT 0,
                assigned_at REAL NOT NULL,
                PRIMARY KEY (account_name, chat_id)
            );
            INSERT OR IGNORE INTO group_assignments_new(account_name, chat_id, title, next_allowed_at, assigned_at)
            SELECT account_name, chat_id, title, next_allowed_at, assigned_at FROM group_assignments;
            DROP TABLE group_assignments;
            ALTER TABLE group_assignments_new RENAME TO group_assignments;
            CREATE INDEX IF NOT EXISTS idx_group_assign_acc ON group_assignments(account_name);
            """
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- Settings ----------
    def init_defaults(self, cfg: Config) -> None:
        defaults = {
            "delay_min": str(cfg.default_delay_min),
            "delay_max": str(cfg.default_delay_max),
            "cycle_gap_min": str(cfg.default_cycle_gap_min),
            "duration_hours": str(cfg.default_duration_hours),
            "global_template_id": "",
        }
        with self._lock:
            for k, v in defaults.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, v),
                )
            self._conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def get_global_timing(self) -> dict[str, int]:
        return {
            "delay_min": int(self.get_setting("delay_min", "90")),
            "delay_max": int(self.get_setting("delay_max", "150")),
            "cycle_gap_min": int(self.get_setting("cycle_gap_min", "60")),
            "duration_hours": int(self.get_setting("duration_hours", "3")),
        }

    # ---------- Accounts ----------
    def sync_sessions_from_disk(self, sessions_dir: Path = SESSIONS_DIR) -> list[str]:
        """Auto-detect *.session files (excluding bot.session) without MAX_AKUN limit."""
        added: list[str] = []
        if not sessions_dir.exists():
            return added
        for p in sorted(sessions_dir.glob("*.session")):
            name = p.stem
            if name == "bot" or name.startswith("tmp_login_"):
                continue
            session_base = str(p.with_suffix(""))
            if not self.get_account(name):
                self.upsert_account(name=name, session_path=session_base, label=name)
                added.append(name)
        return added

    def next_account_name(self) -> str:
        existing = {a["name"] for a in self.list_accounts()}
        idx = 1
        while f"akun{idx}" in existing:
            idx += 1
        return f"akun{idx}"

    def upsert_account(self, name: str, session_path: str, label: str = "") -> None:
        now = time.time()
        clean_label = label or name
        with self._lock:
            self._conn.execute(
                "INSERT INTO accounts(name, label, session_path, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET session_path = excluded.session_path, "
                "label = CASE WHEN ? != '' THEN excluded.label ELSE accounts.label END",
                (name, clean_label, session_path, now, label),
            )
            self._conn.commit()

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM accounts").fetchall()
            accounts = [dict(r) for r in rows]
        accounts.sort(key=lambda a: _natural_sort_key(a["name"]))
        return accounts

    def get_account(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE name = ?", (name,)
            ).fetchone()
            return _row_to_dict(row)

    def update_account(self, name: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "label",
            "enabled",
            "status",
            "status_detail",
            "cooldown_until",
            "last_error",
            "template_id",
            "delay_min",
            "delay_max",
            "cycle_gap_min",
            "duration_hours",
        }
        invalid = set(fields) - allowed
        if invalid:
            raise ValueError(f"Kolom account tidak valid: {invalid}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [name]
        with self._lock:
            self._conn.execute(f"UPDATE accounts SET {cols} WHERE name = ?", vals)
            self._conn.commit()

    def delete_account(self, name: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM accounts WHERE name = ?", (name,))
            self._conn.commit()

    def effective_timing(self, account_name: str) -> dict[str, int]:
        g = self.get_global_timing()
        acc = self.get_account(account_name) or {}
        d_min = acc.get("delay_min") if acc.get("delay_min") is not None else g["delay_min"]
        d_max = acc.get("delay_max") if acc.get("delay_max") is not None else g["delay_max"]
        if d_max < d_min:
            d_max = d_min
        gap = acc.get("cycle_gap_min") if acc.get("cycle_gap_min") is not None else g["cycle_gap_min"]
        dur = acc.get("duration_hours") if acc.get("duration_hours") is not None else g["duration_hours"]
        return {
            "delay_min": int(d_min),
            "delay_max": int(d_max),
            "cycle_gap_min": int(gap),
            "duration_hours": int(dur),
        }

    # ---------- Templates ----------
    def create_template(
        self,
        name: str,
        text: str,
        entities: list[dict[str, Any]],
        media_path: str | None = None,
        media_type: str | None = None,
        video_attrs: list[dict[str, Any]] | None = None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO templates(name, text, entities_json, media_path, media_type, video_attrs_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    text or "",
                    json.dumps(entities, ensure_ascii=False),
                    media_path,
                    media_type,
                    json.dumps(video_attrs, ensure_ascii=False) if video_attrs else None,
                    time.time(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_templates(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM templates ORDER BY id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_template(self, template_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM templates WHERE id = ?", (template_id,)
            ).fetchone()
            return _row_to_dict(row)

    def delete_template(self, template_id: int) -> dict[str, Any] | None:
        tpl = self.get_template(template_id)
        if not tpl:
            return None
        with self._lock:
            self._conn.execute("DELETE FROM templates WHERE id = ?", (template_id,))
            g_id = self.get_setting("global_template_id", "")
            if g_id == str(template_id):
                self._conn.execute(
                    "UPDATE settings SET value = '' WHERE key = 'global_template_id'"
                )
            self._conn.commit()
        return tpl

    def resolve_template_for_account(self, account_name: str) -> dict[str, Any] | None:
        acc = self.get_account(account_name)
        if acc and acc.get("template_id"):
            tpl = self.get_template(int(acc["template_id"]))
            if tpl:
                return tpl
        g_id = self.get_setting("global_template_id", "")
        if g_id.isdigit():
            return self.get_template(int(g_id))
        return None

    # ---------- Groups Cache & Assignments ----------
    def replace_groups_cache(self, account_name: str, groups: list[tuple[int, str]]) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "DELETE FROM groups_cache WHERE account_name = ?", (account_name,)
            )
            self._conn.executemany(
                "INSERT INTO groups_cache(account_name, chat_id, title, updated_at) VALUES (?, ?, ?, ?)",
                [(account_name, int(cid), title, now) for cid, title in groups],
            )
            self._conn.commit()

    def get_groups_cache(self, account_name: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT chat_id, title, updated_at FROM groups_cache "
                "WHERE account_name = ? ORDER BY LOWER(title)",
                (account_name,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_all_assignments_map(self) -> dict[int, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM group_assignments").fetchall()
            return {int(r["chat_id"]): dict(r) for r in rows}

    def get_assignment(self, account_name: str, chat_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM group_assignments WHERE account_name = ? AND chat_id = ?",
                (account_name, int(chat_id)),
            ).fetchone()
            return _row_to_dict(row)

    def get_account_assigned_ids(self, account_name: str) -> set[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT chat_id FROM group_assignments WHERE account_name = ?",
                (account_name,),
            ).fetchall()
            return {int(r["chat_id"]) for r in rows}

    def get_account_assignments(self, account_name: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM group_assignments WHERE account_name = ? ORDER BY LOWER(title)",
                (account_name,),
            ).fetchall()
            return [dict(r) for r in rows]

    def assign_group(self, account_name: str, chat_id: int, title: str) -> str:
        """Assign group to account (multiple accounts may share the same group)."""
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO group_assignments(account_name, chat_id, title, next_allowed_at, assigned_at) "
                "VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT(account_name, chat_id) DO UPDATE SET title = excluded.title",
                (account_name, int(chat_id), title, now),
            )
            self._conn.commit()
            return "assigned"

    def unassign_group(self, account_name: str, chat_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM group_assignments WHERE chat_id = ? AND account_name = ?",
                (int(chat_id), account_name),
            )
            self._conn.commit()

    def set_group_cooldown(self, account_name: str, chat_id: int, until_ts: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE group_assignments SET next_allowed_at = ? WHERE account_name = ? AND chat_id = ?",
                (float(until_ts), account_name, int(chat_id)),
            )
            self._conn.commit()

    def count_assigned_groups(self, account_name: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM group_assignments WHERE account_name = ?",
                (account_name,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # ---------- Logs ----------
    def log_send(self, account_name: str, chat_id: int, status: str, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO send_logs(account_name, chat_id, status, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (account_name, int(chat_id), status, detail[:300], time.time()),
            )
            self._conn.commit()

    def recent_counts(self, account_name: str, since_ts: float) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM send_logs "
                "WHERE account_name = ? AND created_at >= ? GROUP BY status",
                (account_name, float(since_ts)),
            ).fetchall()
            return {r["status"]: int(r["cnt"]) for r in rows}

    def prune_old_logs(self, days: int = 14) -> None:
        cutoff = time.time() - days * 86400
        with self._lock:
            self._conn.execute("DELETE FROM send_logs WHERE created_at < ?", (cutoff,))
            self._conn.commit()
