"""Automatic cleanup so the bot stays small and fast without babysitting."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter

from discord.ext import commands, tasks

from .. import config

log = logging.getLogger("ane.cleanup")
EMPTY_USER_GRACE = 14 * 86400  # users with zero remembered facts are dropped after this long


async def run_cleanup(bot) -> Counter:
    """Prune old data on disk and in RAM. Safe to call at any time."""
    started = time.time()
    rep: Counter = Counter()
    store = bot.store

    for gid in store.list_guild_ids():
        entry = await store.guild(gid)
        data, now = entry.data, time.time()

        # servers the bot has left: keep a grace period, then delete the file
        if bot.get_guild(gid) is not None:
            if data.get("left_at"):
                data["left_at"] = None
                entry.save()
        elif not data.get("left_at"):
            data["left_at"] = now
            entry.save()
        elif now - data["left_at"] > config.GUILD_RETENTION:
            await store.delete_guild(gid)
            rep["guild_files_deleted"] += 1
            continue

        # user memory
        for uid, rec in list(data["users"].items()):
            before = len(rec["facts"])
            rec["facts"] = [f for f in rec["facts"] if now - f["at"] < config.MEMORY_FACT_TTL][-config.AI_MAX_FACTS:]
            rep["facts_pruned"] += before - len(rec["facts"])
            idle = now - rec["last"]
            if idle > config.MEMORY_USER_TTL or (not rec["facts"] and idle > EMPTY_USER_GRACE):
                del data["users"][uid]
                rep["users_pruned"] += 1
            elif before != len(rec["facts"]):
                entry.save()

        # warnings
        for uid, lst in list(data["warnings"].items()):
            keep = [w for w in lst if now - w["at"] < config.WARNING_TTL]
            rep["warnings_pruned"] += len(lst) - len(keep)
            if keep:
                data["warnings"][uid] = keep
            else:
                del data["warnings"][uid]
        if rep["users_pruned"] or rep["warnings_pruned"]:
            entry.save()
        await asyncio.sleep(0)  # be nice to the event loop on large installs

    # reminders that are more than a week overdue (bot was offline / channel gone)
    reminders = store.g["reminders"]
    keep = [r for r in reminders if time.time() - r["due"] < 7 * 86400]
    if len(keep) != len(reminders):
        rep["reminders_pruned"] += len(reminders) - len(keep)
        store.g["reminders"] = keep
        store.global_.save()

    # RAM
    chat = bot.get_cog("Ane")
    if chat:
        rep["ram_context_entries"] += chat.prune_contexts()
    await store.flush_all()
    rep["ram_files_unloaded"] += store.evict_idle(config.STORE_IDLE_EVICT)
    rep["ms"] = int((time.time() - started) * 1000)
    return rep


class Maintenance(commands.Cog):
    hidden = True

    def __init__(self, bot):
        self.bot = bot
        self.last_report: Counter | None = None
        self.last_run: float = 0.0
        self.loop.start()

    def cog_unload(self) -> None:
        self.loop.cancel()

    @tasks.loop(hours=config.CLEANUP_EVERY_HOURS)
    async def loop(self):
        try:
            self.last_report = await run_cleanup(self.bot)
            self.last_run = time.time()
            log.info("Cleanup done: %s", dict(self.last_report))
        except Exception:
            log.exception("Cleanup failed")

    @loop.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(120)


async def setup(bot):
    await bot.add_cog(Maintenance(bot))
