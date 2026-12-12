"""Central configuration. Everything is overridable from the .env file."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _ids(name: str) -> list[int]:
    out = []
    for part in (os.getenv(name) or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip() or "gemini-flash-latest"

OWNER_IDS = _ids("OWNER_IDS")
DEV_GUILD_ID = _int("DEV_GUILD_ID", 0)

DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()
SYNC_ON_START = os.getenv("SYNC_ON_START", "1") not in ("0", "false", "False", "")

# --- Ane ---
AI_COOLDOWN = _float("AI_COOLDOWN_SECONDS", 4)
AI_HISTORY_TURNS = _int("AI_HISTORY_TURNS", 12)
AI_CONTEXT_TTL = _int("AI_CONTEXT_TTL_MINUTES", 20) * 60
AI_MAX_CONCURRENCY = _int("AI_MAX_CONCURRENCY", 4)
AI_MAX_FACTS = _int("AI_MAX_FACTS_PER_USER", 25)
AI_MAX_INPUT_CHARS = 1500
AI_MAX_OUTPUT_TOKENS = 1024

# --- Cleanup ---
CLEANUP_EVERY_HOURS = max(1, _int("CLEANUP_EVERY_HOURS", 6))
MEMORY_USER_TTL = _int("MEMORY_USER_TTL_DAYS", 60) * 86400
MEMORY_FACT_TTL = _int("MEMORY_FACT_TTL_DAYS", 180) * 86400
WARNING_TTL = _int("WARNING_TTL_DAYS", 365) * 86400
GUILD_RETENTION = _int("GUILD_DATA_RETENTION_DAYS", 30) * 86400
STORE_IDLE_EVICT = 30 * 60  # unload idle guild files from RAM after 30 min

# --- Music ---
MUSIC_MAX_QUEUE = _int("MUSIC_MAX_QUEUE", 100)
MUSIC_IDLE_LEAVE = _int("MUSIC_IDLE_LEAVE_SECONDS", 120)
FFMPEG_PATH = os.getenv("FFMPEG_PATH", "").strip()
