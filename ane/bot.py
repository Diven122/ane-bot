from __future__ import annotations

import logging
import os
import pkgutil

import aiohttp
import discord
import wavelink
from discord import app_commands
from discord.ext import commands

from . import config, ui
from .ai.gemini import Gemini
from .keepalive import start_keepalive
from .store import Store
from .utils import UserError

log = logging.getLogger("ane")


class AneTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        store = interaction.client.store  # type: ignore[attr-defined]
        if store.is_blacklisted(interaction.user.id, interaction.guild_id):
            raise UserError("You or this server cannot use this bot.")
        return True

    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = getattr(error, "original", error)
        if isinstance(original, UserError):
            embed = ui.fail(str(original))
        elif isinstance(error, app_commands.MissingPermissions):
            embed = ui.fail("You are missing permissions: " + ", ".join(f"`{p}`" for p in error.missing_permissions))
        elif isinstance(error, app_commands.BotMissingPermissions):
            embed = ui.fail("I am missing permissions: " + ", ".join(f"`{p}`" for p in error.missing_permissions))
        elif isinstance(error, app_commands.CommandOnCooldown):
            embed = ui.warn(f"Slow down. Try again in {error.retry_after:.1f}s.")
        elif isinstance(error, app_commands.CheckFailure):
            embed = ui.fail("You are not allowed to use this command.")
        else:
            cmd = interaction.command.qualified_name if interaction.command else "?"
            log.error("Unhandled error in /%s", cmd, exc_info=original)
            embed = ui.fail("Something went wrong on my side. Please try again.")
        try:
            await ui.respond(interaction, embed, ephemeral=True)
        except discord.HTTPException:
            pass


class AneBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True   # privileged: enable in the developer portal
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            tree_cls=AneTree,
            owner_ids=set(config.OWNER_IDS) or None,
            help_command=None,
            max_messages=None,              # we never need the message cache
            chunk_guilds_at_startup=False,  # do not download member lists
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.store = Store(config.DATA_DIR)
        self.session: aiohttp.ClientSession | None = None
        self.gemini: Gemini | None = None
        self._keepalive = None
        self.lavalink_connected = False

    async def setup_hook(self) -> None:
        await self.store.start()
        self.session = aiohttp.ClientSession()
        model = self.store.g.get("model") or config.GEMINI_MODEL
        self.gemini = Gemini(self.session, config.GEMINI_API_KEY, model,
                             config.GEMINI_FALLBACK_MODEL, config.GEMINI_TIMEOUT)

        if config.KEEPALIVE_PORT:
            self._keepalive = await start_keepalive(self, config.KEEPALIVE_PORT)

        uri = os.getenv("LAVALINK_URI", "").rstrip("/")
        password = os.getenv("LAVALINK_PASSWORD", "")
        if uri and password:
            try:
                node = wavelink.Node(uri=uri, password=password)
                await wavelink.Pool.connect(nodes=[node], client=self)
                self.lavalink_connected = True
                log.info("Lavalink node connection initialized")
            except Exception:
                log.exception("Lavalink connection failed; other bot features remain available")
        else:
            log.warning("LAVALINK_URI or LAVALINK_PASSWORD missing; music unavailable")
        for name in ("ai_chat", "music", "moderation", "utility", "tools", "maintenance", "dev"):
            try:
                await self.load_extension(f"ane.cogs.{name}")
            except Exception:
                log.exception("Failed to load cog %s", name)

        if config.SYNC_ON_START:
            try:
                synced = await self.tree.sync()
                log.info("Synced %d global commands", len(synced))
                if config.DEV_GUILD_ID:
                    dev = await self.tree.sync(guild=discord.Object(id=config.DEV_GUILD_ID))
                    log.info("Synced %d dev commands", len(dev))
            except discord.HTTPException:
                log.exception("Command sync failed")

    async def on_ready(self) -> None:
        log.info("Logged in as %s in %d servers", self.user, len(self.guilds))
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.listening, name="@Ane  |  /help")
        )

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if self.store.is_blacklisted(None, guild.id):
            await guild.leave()
            return
        entry = await self.store.guild(guild.id)
        entry.data["left_at"] = None
        entry.save()

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        import time

        entry = await self.store.guild(guild.id)
        entry.data["left_at"] = time.time()
        entry.save()

    async def close(self) -> None:
        await self.store.close()
        if self._keepalive:
            await self._keepalive.cleanup()
        if self.session:
            await self.session.close()
        await super().close()
