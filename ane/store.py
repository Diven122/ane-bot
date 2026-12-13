"""Tiny JSON-file persistence layer.

* One file per server (data/guilds/<id>.json) + one global file.
* Everything lives in RAM while in use; writes are debounced, atomic
  (tmp file + rename) and run off the event loop.
* Idle guild files are unloaded from RAM automatically.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("ane.store")


def _guild_defaults() -> dict:
    return {
        "v": 1,
        "config": {
            "ai_channels": [],
            "mention_reply": True,
            "persona": "",
            "modlog": None,
            "cases": 0,
        },
        "users": {},       # user_id -> {name, first, last, msgs, facts:[{t, at}]}
        "warnings": {},    # user_id -> [{case, mod, reason, at}]
        "knowledge": [],   # [{id, title, text, at}] taught by admins
        "left_at": None,
    }


def _global_defaults() -> dict:
    return {
        "blacklist": {"users": [], "guilds": []},
        "usage": {"day": "", "ai_calls": 0, "ai_errors": 0},
        "model": None,
        "reminders": [],     # [{id, user, guild, channel, text, due}]
        "reminder_seq": 0,
    }


def _merge(defaults: dict, data: dict) -> dict:
    for k, v in defaults.items():
        if k not in data:
            data[k] = v
        elif isinstance(v, dict) and isinstance(data[k], dict):
            _merge(v, data[k])
    return data


class Entry:
    __slots__ = ("path", "data", "dirty", "last_used")

    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data
        self.dirty = False
        self.last_used = time.time()

    def save(self) -> None:
        """Mark as changed; the background flusher writes it soon."""
        self.dirty = True


class Store:
    def __init__(self, base: Path):
        self.base = base
        self.guild_dir = base / "guilds"
        self.guild_dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Entry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._flusher: asyncio.Task | None = None
        self.global_: Entry | None = None

    # ---------- lifecycle ----------
    async def start(self) -> None:
        self.global_ = await self._load("global", self.base / "global.json", _global_defaults)
        self._flusher = asyncio.create_task(self._flush_loop(), name="store-flush")

    async def close(self) -> None:
        if self._flusher:
            self._flusher.cancel()
        await self.flush_all()

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            try:
                await self.flush_all()
            except Exception:
                log.exception("flush failed")

    # ---------- loading ----------
    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _load(self, key: str, path: Path, defaults: Callable[[], dict]) -> Entry:
        entry = self._cache.get(key)
        if entry:
            entry.last_used = time.time()
            return entry
        async with self._lock(key):
            entry = self._cache.get(key)
            if entry:
                return entry
            data = await asyncio.to_thread(self._read, path)
            entry = Entry(path, _merge(defaults(), data or {}))
            self._cache[key] = entry
            return entry

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            return json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, UnicodeDecodeError):
            bad = path.with_suffix(f".corrupt-{int(time.time())}")
            try:
                os.replace(path, bad)
            except OSError:
                pass
            log.error("Corrupt data file moved to %s", bad)
            return None

    async def guild(self, guild_id: int) -> Entry:
        return await self._load(f"g{guild_id}", self.guild_dir / f"{guild_id}.json", _guild_defaults)

    # ---------- writing ----------
    async def _write(self, entry: Entry) -> None:
        payload = json.dumps(entry.data, separators=(",", ":"), ensure_ascii=False)
        await asyncio.to_thread(self._atomic_write, entry.path, payload)

    @staticmethod
    def _atomic_write(path: Path, payload: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(payload, "utf-8")
        os.replace(tmp, path)

    async def flush_all(self) -> int:
        n = 0
        for key, entry in list(self._cache.items()):
            if entry.dirty:
                entry.dirty = False
                try:
                    async with self._lock(key):
                        await self._write(entry)
                    n += 1
                except Exception:
                    entry.dirty = True
                    log.exception("could not write %s", entry.path)
        return n

    # ---------- maintenance helpers ----------
    def list_guild_ids(self) -> list[int]:
        return [int(p.stem) for p in self.guild_dir.glob("*.json") if p.stem.isdigit()]

    async def delete_guild(self, guild_id: int) -> None:
        self._cache.pop(f"g{guild_id}", None)
        try:
            (self.guild_dir / f"{guild_id}.json").unlink()
        except FileNotFoundError:
            pass

    def evict_idle(self, max_idle: float) -> int:
        now = time.time()
        gone = [k for k, e in self._cache.items()
                if k != "global" and not e.dirty and now - e.last_used > max_idle]
        for k in gone:
            del self._cache[k]
            self._locks.pop(k, None)
        return len(gone)

    def loaded_count(self) -> int:
        return len(self._cache)

    def disk_usage(self) -> int:
        return sum(p.stat().st_size for p in self.base.rglob("*.json") if p.is_file())

    # ---------- global convenience ----------
    @property
    def g(self) -> dict:
        assert self.global_ is not None
        return self.global_.data

    def is_blacklisted(self, user_id: int | None, guild_id: int | None) -> bool:
        bl = self.g["blacklist"]
        return (user_id in bl["users"]) or (guild_id in bl["guilds"])

    def count_ai_call(self, error: bool = False) -> None:
        usage = self.g["usage"]
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if usage["day"] != today:
            usage.update(day=today, ai_calls=0, ai_errors=0)
        usage["ai_errors" if error else "ai_calls"] += 1
        self.global_.save()  # type: ignore[union-attr]
