from __future__ import annotations

import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from .. import ui


class Utility(commands.Cog, name="Utility"):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="See everything Ane can do")
    async def help(self, interaction: discord.Interaction):
        intro = (
            "### Ane\n"
            "Mention **@Ane** in any channel, or ask an admin to run `/ane channel add` "
            "so she chats with everyone in a channel.\n"
            + ui.small("Start a message with // in an Ane channel to talk without her replying.")
        )
        fields = []
        for cog in self.bot.cogs.values():
            if getattr(cog, "hidden", False):
                continue
            lines = []
            for cmd in cog.get_app_commands():
                if isinstance(cmd, app_commands.Group):
                    for sub in cmd.walk_commands():
                        if isinstance(sub, app_commands.Command):
                            lines.append(f"`/{sub.qualified_name}`  {sub.description}")
                else:
                    lines.append(f"`/{cmd.qualified_name}`  {cmd.description}")
            if lines:
                text = "\n".join(lines)
                if len(text) > 1000:
                    text = text[:990].rsplit("\n", 1)[0] + "\n..."
                fields.append((cog.qualified_name, text, False))
        order = {"Ane": 0, "Tools": 1, "Music": 2, "Moderation": 3, "Utility": 4}
        fields.sort(key=lambda f: order.get(f[0], 9))
        await interaction.response.send_message(embed=ui.card(intro, fields=fields, color=ui.ACCENT), ephemeral=True)

    @app_commands.command(name="ping", description="Check the bot's latency")
    async def ping(self, interaction: discord.Interaction):
        start = time.perf_counter()
        await interaction.response.send_message(embed=ui.info("Pinging..."))
        rtt = (time.perf_counter() - start) * 1000
        await interaction.edit_original_response(embed=ui.info(ui.kv(gateway=f"{self.bot.latency * 1000:.0f} ms",
                                                                    api=f"{rtt:.0f} ms")))

    @app_commands.command(name="serverinfo", description="Information about this server")
    @app_commands.guild_only()
    async def serverinfo(self, interaction: discord.Interaction):
        g = interaction.guild
        body = ui.kv(
            owner=f"<@{g.owner_id}>",
            created=ui.ts(g.created_at.timestamp(), "D"),
            members=f"{g.member_count:,}",
            channels=str(len(g.channels)),
            roles=str(len(g.roles)),
            boosts=f"{g.premium_subscription_count} (tier {g.premium_tier})",
        )
        await interaction.response.send_message(
            embed=ui.card(body, title=g.name, thumbnail=g.icon.url if g.icon else None, footer=f"ID {g.id}"))

    @app_commands.command(name="userinfo", description="Information about a member")
    @app_commands.describe(user="Defaults to you")
    @app_commands.guild_only()
    async def userinfo(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        user = user or interaction.user
        try:
            member = await interaction.guild.fetch_member(user.id)
        except discord.NotFound:
            member = None
        pairs = {"account_created": ui.ts(user.created_at.timestamp(), "D")}
        if member:
            if member.joined_at:
                pairs["joined_server"] = ui.ts(member.joined_at.timestamp(), "D")
            roles = [r.mention for r in reversed(member.roles) if not r.is_default()][:8]
            pairs["roles"] = " ".join(roles) or "none"
        await interaction.response.send_message(embed=ui.card(
            ui.kv(**pairs), title=user.display_name, thumbnail=user.display_avatar.url, footer=f"ID {user.id}"))

    @app_commands.command(name="avatar", description="Show someone's avatar")
    @app_commands.describe(user="Defaults to you")
    async def avatar(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        user = user or interaction.user
        await interaction.response.send_message(
            embed=ui.card(f"**{user.display_name}**", image=user.display_avatar.with_size(1024).url))


async def setup(bot):
    await bot.add_cog(Utility(bot))
