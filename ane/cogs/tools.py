"""Productivity tools: AI catch-up summaries, reminders and polls."""
from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ui
from ..ai.helpers import ask_ai
from ..utils import UserError, human_seconds, parse_duration

log = logging.getLogger("ane.tools")

MAX_REMINDERS_PER_USER = 10
MAX_TRANSCRIPT_CHARS = 12000
BAR_WIDTH = 14


# =============================================================== polls
class PollView(discord.ui.View):
    def __init__(self, question: str, options: list[str], author: discord.abc.User, seconds: int):
        super().__init__(timeout=seconds)
        self.question, self.options, self.author = question, options, author
        self.ends_at = time.time() + seconds
        self.votes: dict[int, int] = {}   # user id -> option index
        self.message: discord.Message | None = None
        self.finished = False
        for i, label in enumerate(options):
            btn = discord.ui.Button(label=label[:80], style=discord.ButtonStyle.secondary)
            btn.callback = self._vote_callback(i)
            self.add_item(btn)
        end = discord.ui.Button(label="End poll", style=discord.ButtonStyle.danger)
        end.callback = self._end_callback
        self.add_item(end)

    def embed(self) -> discord.Embed:
        counts = [0] * len(self.options)
        for v in self.votes.values():
            counts[v] += 1
        total = len(self.votes)
        top = max(counts) if total else 0
        blocks = []
        for i, opt in enumerate(self.options):
            share = counts[i] / total if total else 0
            filled = round(share * BAR_WIDTH)
            bar = "━" * filled + "─" * (BAR_WIDTH - filled)
            lead = "**" if self.finished and top and counts[i] == top else ""
            blocks.append(f"{lead}{opt}{lead}\n`{bar}`  {counts[i]}  ·  {share:.0%}")
        status = "POLL ENDED" if self.finished else "POLL"
        tail = "" if self.finished else f"\n\n{ui.small('Ends ' + ui.ts(self.ends_at))}"
        return ui.card(
            f"{ui.small(status)}\n### {self.question}\n\n" + "\n\n".join(blocks) + tail,
            color=ui.ACCENT,
            footer=f"{total} vote{'s' if total != 1 else ''}  ·  Started by {self.author.display_name}",
        )

    def _vote_callback(self, index: int):
        async def callback(interaction: discord.Interaction):
            self.votes[interaction.user.id] = index
            await interaction.response.edit_message(embed=self.embed(), view=self)
        return callback

    async def _end_callback(self, interaction: discord.Interaction):
        allowed = interaction.user.id == self.author.id or interaction.user.guild_permissions.manage_messages
        if not allowed:
            await interaction.response.send_message(
                embed=ui.fail("Only the poll's creator or a moderator can end it."), ephemeral=True)
            return
        await self._finish()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _finish(self) -> None:
        self.finished = True
        for item in self.children:
            item.disabled = True
        self.stop()

    async def on_timeout(self) -> None:
        await self._finish()
        if self.message:
            try:
                await self.message.edit(embed=self.embed(), view=self)
            except discord.HTTPException:
                pass


# ============================================================ the cog
class Tools(commands.Cog, name="Tools"):
    remind = app_commands.Group(name="remind", description="Personal reminders", guild_only=True)

    def __init__(self, bot):
        self.bot = bot
        self.deliver.start()

    def cog_unload(self) -> None:
        self.deliver.cancel()

    # ------------------------------------------------------------ catch-up
    @app_commands.command(name="catchup", description="Ane summarizes what you missed in this channel")
    @app_commands.describe(messages="How many recent messages to read (10-200)",
                           public="Post the summary for everyone instead of just you")
    @app_commands.checks.cooldown(1, 30.0, key=lambda i: (i.guild_id, i.user.id))
    @app_commands.checks.bot_has_permissions(read_message_history=True)
    @app_commands.guild_only()
    async def catchup(self, interaction: discord.Interaction, messages: app_commands.Range[int, 10, 200] = 60,
                      public: bool = False):
        await interaction.response.defer(ephemeral=not public)
        lines: list[str] = []
        async for m in interaction.channel.history(limit=messages):
            text = m.clean_content.strip()
            if not text or m.type not in (discord.MessageType.default, discord.MessageType.reply):
                continue
            lines.append(f"{m.author.display_name}: {text[:300]}")
        if len(lines) < 3:
            raise UserError("There isn't enough conversation here to summarize.")
        lines.reverse()  # oldest first
        transcript = "\n".join(lines)[-MAX_TRANSCRIPT_CHARS:]

        system = (
            "You write catch-up summaries of Discord conversations for someone who was away. "
            "Be concrete and brief (under 220 words). Use short bullet points under these labels, skipping any that "
            "do not apply: 'What happened', 'Decisions', 'Open questions', 'Action items' (with who is responsible). "
            "Do not invent anything that is not in the transcript. Ignore chit-chat. No emoji."
        )
        summary = await ask_ai(
            self.bot, system, [{"role": "user", "parts": [{"text": transcript}]}], max_tokens=700, temperature=0.3)
        embed = ui.card(summary[:3900], title="Catch-up", color=ui.ACCENT,
                        footer=f"Summary of the last {len(lines)} messages in #{interaction.channel.name}")
        await interaction.edit_original_response(embed=embed)

    # --------------------------------------------------------------- polls
    @app_commands.command(name="poll", description="Create a poll with buttons")
    @app_commands.describe(question="What are you asking?",
                           options="2-5 choices separated by |  (e.g. Pizza | Sushi | Tacos)",
                           duration="How long it runs, e.g. 30m, 6h, 2d (default 24h, max 7d)")
    @app_commands.guild_only()
    async def poll(self, interaction: discord.Interaction, question: app_commands.Range[str, 3, 200],
                   options: str, duration: str = "24h"):
        opts = [o.strip() for o in options.split("|") if o.strip()]
        if not 2 <= len(opts) <= 5:
            raise UserError("Give between 2 and 5 options, separated by `|`.")
        if len(set(o.lower() for o in opts)) != len(opts):
            raise UserError("Options must be different from each other.")
        seconds = parse_duration(duration)
        if not 60 <= seconds <= 7 * 86400:
            raise UserError("Duration must be between 1 minute and 7 days.")
        view = PollView(question.strip(), opts, interaction.user, seconds)
        await interaction.response.send_message(embed=view.embed(), view=view)
        view.message = await interaction.original_response()

    # ----------------------------------------------------------- reminders
    @remind.command(name="add", description="Remind you about something later")
    @app_commands.describe(delay="When, e.g. 10m, 2h, 1d, 1h30m", text="What should I remind you about?")
    async def remind_add(self, interaction: discord.Interaction, delay: str, text: app_commands.Range[str, 1, 300]):
        seconds = parse_duration(delay)
        if not 30 <= seconds <= 90 * 86400:
            raise UserError("Pick a delay between 30 seconds and 90 days.")
        store = self.bot.store
        mine = [r for r in store.g["reminders"] if r["user"] == interaction.user.id]
        if len(mine) >= MAX_REMINDERS_PER_USER:
            raise UserError(f"You can have at most {MAX_REMINDERS_PER_USER} active reminders.")
        store.g["reminder_seq"] += 1
        rid = store.g["reminder_seq"]
        due = time.time() + seconds
        store.g["reminders"].append({
            "id": rid, "user": interaction.user.id, "guild": interaction.guild_id,
            "channel": interaction.channel_id, "text": text.strip(), "due": due,
        })
        store.global_.save()
        await interaction.response.send_message(embed=ui.ok(
            f"I'll remind you {ui.ts(due)} ({human_seconds(seconds)}).\n{ui.small(text.strip()[:200])}\n"
            + ui.small(f"Reminder `{rid}`")))

    @remind.command(name="list", description="Show your active reminders")
    async def remind_list(self, interaction: discord.Interaction):
        mine = sorted((r for r in self.bot.store.g["reminders"] if r["user"] == interaction.user.id),
                      key=lambda r: r["due"])
        body = "\n".join(f"`{r['id']}` {ui.ts(r['due'])}\n{ui.small(r['text'][:120])}" for r in mine) \
            or "You have no active reminders."
        await interaction.response.send_message(embed=ui.info(body, "Your reminders"), ephemeral=True)

    @remind.command(name="cancel", description="Cancel one of your reminders")
    @app_commands.describe(reminder_id="The number shown in /remind list")
    async def remind_cancel(self, interaction: discord.Interaction, reminder_id: int):
        store = self.bot.store
        keep = [r for r in store.g["reminders"] if not (r["id"] == reminder_id and r["user"] == interaction.user.id)]
        if len(keep) == len(store.g["reminders"]):
            raise UserError("You have no reminder with that number.")
        store.g["reminders"] = keep
        store.global_.save()
        await interaction.response.send_message(embed=ui.ok("Reminder cancelled."), ephemeral=True)

    @tasks.loop(seconds=20)
    async def deliver(self):
        store = self.bot.store
        now = time.time()
        due = [r for r in store.g["reminders"] if r["due"] <= now]
        if not due:
            return
        store.g["reminders"] = [r for r in store.g["reminders"] if r["due"] > now]
        store.global_.save()
        for r in due:
            late = now - r["due"] > 120
            embed = ui.card(
                f"{ui.small('REMINDER' + ('  ·  delivered late' if late else ''))}\n{r['text']}", color=ui.ACCENT)
            mention = discord.AllowedMentions(users=[discord.Object(id=r["user"])])
            sent = False
            channel = self.bot.get_channel(r["channel"])
            if channel:
                try:
                    await channel.send(content=f"<@{r['user']}>", embed=embed, allowed_mentions=mention)
                    sent = True
                except discord.HTTPException:
                    pass
            if not sent:
                try:
                    user = await self.bot.fetch_user(r["user"])
                    await user.send(embed=embed)
                except discord.HTTPException:
                    log.info("Could not deliver reminder %s", r["id"])

    @deliver.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Tools(bot))
