from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
SESSIONS_DIR = STORAGE_DIR / "sessions"
MEDIA_DIR = BASE_DIR / "media"
DB_PATH = STORAGE_DIR / "jaseb.db"
BOT_SESSION_PATH = SESSIONS_DIR / "bot"

# Batas pengaman minimum agar trafik tetap terkendali
MIN_DELAY_SECONDS = 60
MIN_CYCLE_GAP_MINUTES = 30
MIN_DURATION_HOURS = 1
MAX_DURATION_HOURS = 168  # 7 hari

load_dotenv(BASE_DIR / ".env")


def _req_int(name: str) -> int:
    val = os.getenv(name, "").strip()
    if not val:
        raise ValueError(f"Environment variable {name} belum diisi di .env")
    return int(val)


def _req_str(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise ValueError(f"Environment variable {name} belum diisi di .env")
    return val


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    bot_token: str
    owner_id: int
    default_delay_min: int = 90
    default_delay_max: int = 150
    default_cycle_gap_min: int = 60
    default_duration_hours: int = 3
    error_notify_cooldown: int = 120


def load_config(require_bot: bool = True) -> Config:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)

    api_id = _req_int("API_ID")
    api_hash = _req_str("API_HASH")
    bot_token = _req_str("BOT_TOKEN") if require_bot else os.getenv("BOT_TOKEN", "").strip()
    owner_id = _req_int("OWNER_ID") if require_bot else int(os.getenv("OWNER_ID", "0") or 0)

    d_min = max(MIN_DELAY_SECONDS, int(os.getenv("DEFAULT_DELAY_MIN", "90")))
    d_max = max(d_min, int(os.getenv("DEFAULT_DELAY_MAX", "150")))
    gap = max(MIN_CYCLE_GAP_MINUTES, int(os.getenv("DEFAULT_CYCLE_GAP_MIN", "60")))
    dur = max(MIN_DURATION_HOURS, min(MAX_DURATION_HOURS, int(os.getenv("DEFAULT_DURATION_HOURS", "3"))))
    notify_cd = max(15, int(os.getenv("ERROR_NOTIFY_COOLDOWN", "120")))

    return Config(
        api_id=api_id,
        api_hash=api_hash,
        bot_token=bot_token,
        owner_id=owner_id,
        default_delay_min=d_min,
        default_delay_max=d_max,
        default_cycle_gap_min=gap,
        default_duration_hours=dur,
        error_notify_cooldown=notify_cd,
    )
