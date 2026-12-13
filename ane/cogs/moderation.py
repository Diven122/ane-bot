"""Moderation with case numbers, warnings and an optional mod-log channel."""
from __future__ import annotations

import datetime as dt
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from .. import ui
from ..utils import UserError, parse_duration, human_seconds

Reason = app_commands.Range[str, 1, 300]
DEFAULT_REASON = "No reason provided"


class Moderation(commands.Cog, name="Moderation"):
    def __init__(self, bot):
        self.bot = bot

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _check_target(interaction: discord.Interaction, member: discord.Member, action: str) -> None:
        guild = interaction.guild
        if member.id == interaction.user.id:
            raise UserError(f"You can't {action} yourself.")
        if member.id == guild.me.id:
            raise UserError(f"I won't {action} myself.")
        if member.id == guild.owner_id:
            raise UserError(f"You can't {action} the server owner.")
        if interaction.user.id != guild.owner_id and member.top_role >= interaction.user.top_role:
            raise UserError("That member's top role is equal to or higher than yours.")
        if member.top_role >= guild.me.top_role:
            raise UserError("That member's top role is equal to or higher than mine.")

    async def _case(self, interaction: discord.Interaction, action: str, target: discord.abc.User, reason: str,
                    extra: str = "") -> int:
        entry = await self.bot.store.guild(interaction.guild_id)
        cfg = entry.data["config"]
        cfg["cases"] += 1
        case = cfg["cases"]
        entry.save()
        if cfg.get("modlog"):
            channel = interaction.guild.get_channel(cfg["modlog"])
            if channel:
                body = (
                    f"{ui.small(action.upper() + '  ·  CASE #' + str(case))}\n"
                    + ui.kv(user=f"{target.mention} (`{target.id}`)", moderator=interaction.user.mention, reason=reason)
                    + (f"\n{extra}" if extra else "")
                )
                try:
                    await channel.send(embed=ui.card(body, color=ui.WARN, timestamp=True))
                except discord.HTTPException:
                    pass
        return case

    @staticmethod
    def _result(action: str, target: discord.abc.User, case: int, reason: str, extra: str = "") -> discord.Embed:
        body = f"{ui.small(action.upper() + '  ·  CASE #' + str(case))}\n**{target.display_name}**{extra}\n{reason}"
        return ui.card(body, color=ui.WARN)

    # --------------------------------------------------------------- commands
    @app_commands.command(name="kick", description="Kick a member")
    @app_commands.describe(member="Member to kick", reason="Why")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.has_permissions(kick_members=True)
    @app_commands.checks.bot_has_permissions(kick_members=True)
    @app_commands.guild_only()
    async def kick(self, interaction: discord.Interaction, member: discord.Member, reason: Reason = DEFAULT_REASON):
        self._check_target(interaction, member, "kick")
        await member.kick(reason=f"{interaction.user}: {reason}")
        case = await self._case(interaction, "kick", member, reason)
        await interaction.response.send_message(embed=self._result("Kicked", member, case, reason))

    @app_commands.command(name="ban", description="Ban a user")
    @app_commands.describe(user="User to ban", reason="Why", delete_days="Delete their messages from the last N days")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @app_commands.guild_only()
    async def ban(self, interaction: discord.Interaction, user: discord.User, reason: Reason = DEFAULT_REASON,
                  delete_days: app_commands.Range[int, 0, 7] = 0):
        try:
            member = await interaction.guild.fetch_member(user.id)
        except discord.NotFound:
            member = None
        if member:
            self._check_target(interaction, member, "ban")
        elif user.id == interaction.user.id:
            raise UserError("You can't ban yourself.")
        await interaction.guild.ban(user, reason=f"{interaction.user}: {reason}", delete_message_seconds=delete_days * 86400)
        case = await self._case(interaction, "ban", user, reason)
        await interaction.response.send_message(embed=self._result("Banned", user, case, reason))

    @app_commands.command(name="unban", description="Unban a user by ID")
    @app_commands.describe(user_id="The user's ID", reason="Why")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @app_commands.guild_only()
    async def unban(self, interaction: discord.Interaction, user_id: str, reason: Reason = DEFAULT_REASON):
        if not user_id.strip().isdigit():
            raise UserError("Provide the numeric user ID.")
        try:
            ban = await interaction.guild.fetch_ban(discord.Object(id=int(user_id)))
        except discord.NotFound:
            raise UserError("That user is not banned.")
        await interaction.guild.unban(ban.user, reason=f"{interaction.user}: {reason}")
        case = await self._case(interaction, "unban", ban.user, reason)
        await interaction.response.send_message(embed=self._result("Unbanned", ban.user, case, reason))

    @app_commands.command(name="timeout", description="Temporarily mute a member")
    @app_commands.describe(member="Member", duration="e.g. 10m, 2h, 1d, 1h30m (max 28d)", reason="Why")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def timeout(self, interaction: discord.Interaction, member: discord.Member, duration: str,
                      reason: Reason = DEFAULT_REASON):
        seconds = parse_duration(duration)
        if not 10 <= seconds <= 28 * 86400:
            raise UserError("Duration must be between 10 seconds and 28 days.")
        self._check_target(interaction, member, "timeout")
        await member.timeout(dt.timedelta(seconds=seconds), reason=f"{interaction.user}: {reason}")
        case = await self._case(interaction, "timeout", member, reason, f"**Duration** {human_seconds(seconds)}")
        await interaction.response.send_message(
            embed=self._result("Timed out", member, case, reason, f"  ·  {human_seconds(seconds)}"))

    @app_commands.command(name="untimeout", description="Remove a member's timeout")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def untimeout(self, interaction: discord.Interaction, member: discord.Member):
        if not member.is_timed_out():
            raise UserError("That member isn't timed out.")
        await member.timeout(None, reason=f"{interaction.user}: timeout removed")
        await interaction.response.send_message(embed=ui.ok(f"Timeout removed for **{member.display_name}**."))

    @app_commands.command(name="warn", description="Warn a member")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: Reason):
        if member.bot:
            raise UserError("You can't warn a bot.")
        self._check_target(interaction, member, "warn")
        case = await self._case(interaction, "warn", member, reason)
        entry = await self.bot.store.guild(interaction.guild_id)
        lst = entry.data["warnings"].setdefault(str(member.id), [])
        lst.append({"case": case, "mod": interaction.user.id, "reason": reason, "at": time.time()})
        entry.save()
        try:
            await member.send(embed=ui.warn(
                f"You were warned in **{interaction.guild.name}**.\n{ui.kv(reason=reason)}"))
        except discord.HTTPException:
            pass
        await interaction.response.send_message(
            embed=self._result("Warned", member, case, reason, f"  ·  {len(lst)} warning(s) total"))

    @app_commands.command(name="warnings", description="List a member's warnings")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def warnings(self, interaction: discord.Interaction, member: discord.Member):
        entry = await self.bot.store.guild(interaction.guild_id)
        lst = entry.data["warnings"].get(str(member.id), [])
        if not lst:
            body = "No warnings on record."
        else:
            body = "\n".join(
                f"`#{w['case']}` {ui.ts(w['at'], 'd')}  ·  <@{w['mod']}>\n{ui.small(w['reason'][:150])}" for w in lst[-10:]
            )
        await interaction.response.send_message(
            embed=ui.info(body, f"Warnings for {member.display_name}"), ephemeral=True)

    @app_commands.command(name="clearwarnings", description="Remove all warnings of a member")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def clearwarnings(self, interaction: discord.Interaction, member: discord.Member):
        entry = await self.bot.store.guild(interaction.guild_id)
        removed = entry.data["warnings"].pop(str(member.id), [])
        entry.save()
        await interaction.response.send_message(
            embed=ui.ok(f"Removed **{len(removed)}** warning(s) from **{member.display_name}**."))

    @app_commands.command(name="purge", description="Bulk delete recent messages")
    @app_commands.describe(amount="How many messages (1-100)", user="Only delete messages from this member")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.checks.bot_has_permissions(manage_messages=True, read_message_history=True)
    @app_commands.guild_only()
    async def purge(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100],
                    user: Optional[discord.Member] = None):
        await interaction.response.defer(ephemeral=True)
        count = 0

        def check(m: discord.Message) -> bool:
            nonlocal count
            if count >= amount or (user and m.author.id != user.id) or m.pinned:
                return False
            count += 1
            return True

        deleted = await interaction.channel.purge(limit=200 if user else amount, check=check, bulk=True)
        await interaction.edit_original_response(embed=ui.ok(f"Deleted **{len(deleted)}** message(s)."))

    @app_commands.command(name="slowmode", description="Set slowmode for a channel")
    @app_commands.describe(seconds="0 turns it off (max 21600)", channel="Defaults to this channel")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600],
                       channel: Optional[discord.TextChannel] = None):
        channel = channel or interaction.channel
        await channel.edit(slowmode_delay=seconds, reason=f"{interaction.user}: slowmode")
        text = "Slowmode disabled" if seconds == 0 else f"Slowmode set to **{human_seconds(seconds)}**"
        await interaction.response.send_message(embed=ui.ok(f"{text} in {channel.mention}."))

    async def _set_lock(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel], lock: bool):
        channel = channel or interaction.channel
        role = interaction.guild.default_role
        ow = channel.overwrites_for(role)
        ow.send_messages = False if lock else None
        await channel.set_permissions(role, overwrite=ow, reason=f"{interaction.user}: {'lock' if lock else 'unlock'}")
        await interaction.response.send_message(
            embed=ui.ok(f"{channel.mention} is now {'locked' if lock else 'unlocked'}."))

    @app_commands.command(name="lock", description="Stop @everyone from sending messages in a channel")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def lock(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await self._set_lock(interaction, channel, True)

    @app_commands.command(name="unlock", description="Let @everyone send messages in a channel again")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def unlock(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await self._set_lock(interaction, channel, False)

    @app_commands.command(name="modlog", description="Set (or clear) the moderation log channel")
    @app_commands.describe(channel="Leave empty to disable the mod log")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def modlog(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        entry = await self.bot.store.guild(interaction.guild_id)
        entry.data["config"]["modlog"] = channel.id if channel else None
        entry.save()
        await interaction.response.send_message(
            embed=ui.ok(f"Mod log set to {channel.mention}." if channel else "Mod log disabled."))


async def setup(bot):
    await bot.add_cog(Moderation(bot))
