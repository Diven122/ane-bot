"""Visual language of the bot: flat, dark-blended cards, no emoji, subtle small text."""
from __future__ import annotations

import datetime as dt

import discord

BASE = 0x2B2D31      # blends with Discord's dark theme
ACCENT = 0x8B7CF6    # soft violet
OK = 0x3ECF8E
WARN = 0xF5A524
BAD = 0xEF4444


def card(
    description: str | None = None,
    *,
    title: str | None = None,
    color: int = BASE,
    fields: list[tuple[str, str, bool]] | None = None,
    footer: str | None = None,
    thumbnail: str | None = None,
    image: str | None = None,
    timestamp: bool = False,
) -> discord.Embed:
    e = discord.Embed(title=title, description=description, color=color)
    for name, value, inline in fields or []:
        e.add_field(name=name, value=value[:1024] or "-", inline=inline)
    if footer:
        e.set_footer(text=footer)
    if thumbnail:
        e.set_thumbnail(url=thumbnail)
    if image:
        e.set_image(url=image)
    if timestamp:
        e.timestamp = dt.datetime.now(dt.timezone.utc)
    return e


def ok(text: str) -> discord.Embed:
    return card(text, color=OK)


def fail(text: str) -> discord.Embed:
    return card(text, color=BAD)


def warn(text: str) -> discord.Embed:
    return card(text, color=WARN)


def info(text: str, title: str | None = None) -> discord.Embed:
    return card(text, title=title, color=BASE)


def small(text: str) -> str:
    """Discord 'subtext' line (renders small and muted)."""
    return f"-# {text}"


def ts(unix: float | int, style: str = "R") -> str:
    return f"<t:{int(unix)}:{style}>"


def kv(**pairs: str) -> str:
    """Aligned label/value lines using bold labels."""
    return "\n".join(f"**{k.replace('_', ' ').title()}**  {v}" for k, v in pairs.items())


async def respond(
    interaction: discord.Interaction,
    embed: discord.Embed | None = None,
    *,
    ephemeral: bool = False,
    **kwargs,
):
    """Send or follow up, whichever is still valid for this interaction."""
    if interaction.response.is_done():
        return await interaction.followup.send(embed=embed, ephemeral=ephemeral, **kwargs)
    return await interaction.response.send_message(embed=embed, ephemeral=ephemeral, **kwargs)
