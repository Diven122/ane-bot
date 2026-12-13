"""Developer-only tools. Registered ONLY in DEV_GUILD_ID and locked to OWNER_IDS."""
from __future__ import annotations

import logging
import time
from typing import Literal

import discord
import psutil
from discord import app_commands
from discord.ext import commands

from .. import config, ui
from ..ai.gemini import GeminiError
from ..utils import UserError, human_seconds
from .maintenance import run_cleanup

log = logging.getLogger("ane.dev")
COGS = ["ai_chat", "music", "moderation", "utility", "maintenance", "dev"]


class DevGroup(app_commands.Group):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await interaction.client.is_owner(interaction.user)


class Dev(commands.Cog, name="Dev"):
    hidden = True
    dev = DevGroup(
        name="dev",
        description="Developer tools",
        guild_ids=[config.DEV_GUILD_ID],
        default_permissions=discord.Permissions(administrator=True),
    )

    def __init__(self, bot):
        self.bot = bot
        self.started = time.time()
        self.process = psutil.Process()

    # ------------------------------------------------------------------ stats
    @dev.command(name="stats", description="Runtime statistics")
    async def stats(self, interaction: discord.Interaction):
        bot, store = self.bot, self.bot.store
        music = bot.get_cog("Music")
        chat = bot.get_cog("Ane")
        usage = store.g["usage"]
        mem = self.process.memory_info().rss / 1024 / 1024
        body = ui.kv(
            uptime=human_seconds(int(time.time() - self.started)),
            gateway=f"{bot.latency * 1000:.0f} ms",
            servers=str(len(bot.guilds)),
            cached_users=str(len(bot.users)),
            voice_players=str(len(music.players) if music else 0),
            ram=f"{mem:.0f} MB",
            cpu=f"{self.process.cpu_percent(interval=None):.0f}%",
            model=f"`{bot.gemini.model}`",
            ai_calls_today=f"{usage['ai_calls']} ({usage['ai_errors']} errors)",
            live_chat_contexts=str(len(chat.contexts) if chat else 0),
            guild_files_in_ram=str(store.loaded_count() - 1),
            data_on_disk=f"{store.disk_usage() / 1024:.1f} KB",
        )
        await interaction.response.send_message(embed=ui.info(body, "Ane runtime"), ephemeral=True)

    @dev.command(name="guilds", description="List the biggest servers")
    async def guilds(self, interaction: discord.Interaction):
        top = sorted(self.bot.guilds, key=lambda g: g.member_count or 0, reverse=True)[:15]
        body = "\n".join(f"`{g.id}`  **{g.name[:30]}**  {g.member_count:,}" for g in top) or "none"
        await interaction.response.send_message(
            embed=ui.info(body, f"Servers ({len(self.bot.guilds)})"), ephemeral=True)

    @dev.command(name="cleanup", description="Run the automatic cleanup right now")
    async def cleanup(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        rep = await run_cleanup(self.bot)
        body = "\n".join(f"**{k.replace('_', ' ')}**  {v}" for k, v in rep.items())
        await interaction.edit_original_response(embed=ui.ok(body or "Nothing to clean."))

    # ----------------------------------------------------------------- memory
    @dev.command(name="memory", description="Inspect Ane's memory of a server or user")
    @app_commands.describe(guild_id="Server ID", user_id="Optional user ID for full detail")
    async def memory(self, interaction: discord.Interaction, guild_id: str, user_id: str = ""):
        if not guild_id.isdigit():
            raise UserError("guild_id must be numeric.")
        entry = await self.bot.store.guild(int(guild_id))
        users = entry.data["users"]
        if user_id:
            rec = users.get(user_id)
            if not rec:
                raise UserError("No memory for that user.")
            facts = "\n".join(f"- {f['t']}" for f in rec["facts"]) or "no facts"
            body = f"**{rec['name']}**  ·  {rec['msgs']} messages  ·  last seen {ui.ts(rec['last'])}\n{facts}"
        else:
            top = sorted(users.items(), key=lambda kv: kv[1]["msgs"], reverse=True)[:10]
            body = f"**{len(users)}** users remembered\n" + "\n".join(
                f"`{uid}` {r['name']}  ·  {len(r['facts'])} facts  ·  {r['msgs']} msgs" for uid, r in top)
        await interaction.response.send_message(embed=ui.info(body[:3900], "Memory"), ephemeral=True)

    @dev.command(name="forget", description="Delete one user's memory in a server")
    async def forget(self, interaction: discord.Interaction, guild_id: str, user_id: str):
        if not (guild_id.isdigit() and user_id.isdigit()):
            raise UserError("IDs must be numeric.")
        entry = await self.bot.store.guild(int(guild_id))
        gone = entry.data["users"].pop(user_id, None) is not None
        entry.save()
        await interaction.response.send_message(
            embed=ui.ok("Memory removed." if gone else "Nothing stored for that user."), ephemeral=True)

    # --------------------------------------------------------------- blocking
    @dev.command(name="block", description="Blacklist a user or server")
    @app_commands.describe(kind="user or server", target_id="Discord ID", leave="Also leave the server")
    async def block(self, interaction: discord.Interaction, kind: Literal["user", "server"], target_id: str,
                    leave: bool = True):
        if not target_id.isdigit():
            raise UserError("ID must be numeric.")
        tid = int(target_id)
        bl = self.bot.store.g["blacklist"]
        key = "users" if kind == "user" else "guilds"
        if tid not in bl[key]:
            bl[key].append(tid)
            self.bot.store.global_.save()
        if kind == "server" and leave and (g := self.bot.get_guild(tid)):
            await g.leave()
        await interaction.response.send_message(embed=ui.ok(f"Blocked {kind} `{tid}`."), ephemeral=True)

    @dev.command(name="unblock", description="Remove a user or server from the blacklist")
    async def unblock(self, interaction: discord.Interaction, kind: Literal["user", "server"], target_id: str):
        if not target_id.isdigit():
            raise UserError("ID must be numeric.")
        bl = self.bot.store.g["blacklist"]
        key = "users" if kind == "user" else "guilds"
        if int(target_id) in bl[key]:
            bl[key].remove(int(target_id))
            self.bot.store.global_.save()
        await interaction.response.send_message(embed=ui.ok(f"Unblocked {kind} `{target_id}`."), ephemeral=True)

    @dev.command(name="blocklist", description="Show the blacklist")
    async def blocklist(self, interaction: discord.Interaction):
        bl = self.bot.store.g["blacklist"]
        body = ui.kv(users=", ".join(map(str, bl["users"])) or "none",
                     servers=", ".join(map(str, bl["guilds"])) or "none")
        await interaction.response.send_message(embed=ui.info(body, "Blacklist"), ephemeral=True)

    @dev.command(name="leave", description="Make the bot leave a server")
    async def leave(self, interaction: discord.Interaction, guild_id: str):
        g = self.bot.get_guild(int(guild_id)) if guild_id.isdigit() else None
        if not g:
            raise UserError("I'm not in that server.")
        await g.leave()
        await interaction.response.send_message(embed=ui.ok(f"Left **{g.name}**."), ephemeral=True)

    # -------------------------------------------------------------- operations
    @dev.command(name="model", description="Switch the Gemini model at runtime (saved)")
    @app_commands.describe(name="Model id, e.g. gemini-flash-latest")
    async def model(self, interaction: discord.Interaction, name: str):
        name = name.strip()
        self.bot.gemini.model = name
        self.bot.store.g["model"] = name
        self.bot.store.global_.save()
        await interaction.response.send_message(embed=ui.ok(f"Model is now `{name}`."), ephemeral=True)

    @dev.command(name="ai", description="Test the Gemini connection and show latency or the exact error")
    async def ai(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        g = self.bot.gemini
        started = time.perf_counter()
        try:
            out = await g.generate("Reply with one short word.", [{"role": "user", "parts": [{"text": "Say pong"}]}],
                                   max_tokens=200, temperature=0)
        except GeminiError as e:
            body = ui.kv(model=f"`{g.model}`", fallback=f"`{g.fallback or 'none'}`", error=e.kind,
                         after=f"{time.perf_counter() - started:.1f}s") + f"\n```{str(e)[:700]}```"
            await interaction.edit_original_response(embed=ui.fail(body))
            return
        body = ui.kv(model=f"`{g.model}`", reply=out[:40], latency=f"{time.perf_counter() - started:.1f}s",
                     thinking_disabled=str(g.thinking_off))
        await interaction.edit_original_response(embed=ui.ok(body))

    @dev.command(name="sync", description="Re-sync slash commands with Discord")
    async def sync(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        g = await self.bot.tree.sync()
        d = await self.bot.tree.sync(guild=discord.Object(id=config.DEV_GUILD_ID))
        await interaction.edit_original_response(embed=ui.ok(f"Synced {len(g)} global and {len(d)} dev commands."))

    @dev.command(name="reload", description="Hot-reload a cog without restarting")
    async def reload(self, interaction: discord.Interaction, cog: Literal["ai_chat", "music", "moderation", "utility", "tools", "maintenance"]):
        await interaction.response.defer(ephemeral=True)
        await self.bot.reload_extension(f"ane.cogs.{cog}")
        await interaction.edit_original_response(embed=ui.ok(f"Reloaded `{cog}`. Run /dev sync if commands changed."))

    @dev.command(name="flush", description="Write all pending data to disk now")
    async def flush(self, interaction: discord.Interaction):
        n = await self.bot.store.flush_all()
        await interaction.response.send_message(embed=ui.ok(f"Wrote {n} file(s)."), ephemeral=True)


async def setup(bot):
    if not config.DEV_GUILD_ID:
        log.warning("DEV_GUILD_ID not set: /dev commands are disabled.")
        return
    await bot.add_cog(Dev(bot))
