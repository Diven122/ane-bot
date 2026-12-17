"""Ane music player using Lavalink v4 / Wavelink 3 instead of yt-dlp/FFmpeg."""
from __future__ import annotations

import asyncio
import logging
import random
import re
from collections import deque
from dataclasses import dataclass

import discord
import wavelink
from discord import app_commands
from discord.ext import commands

from .. import config, ui
from ..utils import UserError, fmt_duration

log = logging.getLogger("ane.music")
LOOP_MODES = ("off", "track", "queue")
URL_RE = re.compile(r"^https?://", re.I)


def clean(text: str | None, limit: int = 90) -> str:
    text = (text or "Unknown").replace("[", "(").replace("]", ")").replace("\n", " ")
    return text[:limit - 1] + "…" if len(text) > limit else text


@dataclass
class Track:
    audio: wavelink.Playable
    requester: discord.abc.User

    @property
    def title(self):
        return self.audio.title

    @property
    def webpage_url(self):
        return self.audio.uri or ""

    @property
    def uploader(self):
        return self.audio.author

    @property
    def thumbnail(self):
        return self.audio.artwork

    @property
    def duration(self):
        return self.audio.length // 1000 if self.audio.length else None


class GuildPlayer:
    def __init__(self, cog: "Music", guild: discord.Guild, text_channel):
        self.cog = cog
        self.guild = guild
        self.text_channel = text_channel
        self.queue: deque[Track] = deque()
        self.current: Track | None = None
        self.loop = "off"
        self.volume = 50
        self.lock = asyncio.Lock()
        self.card: discord.Message | None = None
        self.card_view: PlayerView | None = None
        self.idle_task: asyncio.Task | None = None
        self.force_next = False

    @property
    def vc(self) -> wavelink.Player | None:
        vc = self.guild.voice_client
        return vc if isinstance(vc, wavelink.Player) else None

    def card_embed(self):
        t = self.current
        if not t:
            return ui.info("Nothing is playing.")
        status = "PAUSED" if self.vc and self.vc.paused else "NOW PLAYING"
        description = f"{ui.small(status)}\n### [{clean(t.title)}]({t.webpage_url})\n{clean(t.uploader, 60)}"
        if self.queue:
            description += f"\n\n{ui.small('Next: ' + clean(self.queue[0].title))}"
        footer = f"{fmt_duration(t.duration)}  ·  Requested by {t.requester.display_name}  ·  Volume {self.volume}%"
        return ui.card(description, color=ui.ACCENT, thumbnail=t.thumbnail, footer=footer)

    async def clear_card(self):
        if self.card_view:
            self.card_view.stop()
        if self.card:
            try:
                await self.card.edit(view=None)
            except discord.HTTPException:
                pass
        self.card = self.card_view = None

    async def post_card(self):
        await self.clear_card()
        try:
            self.card_view = PlayerView(self)
            self.card = await self.text_channel.send(embed=self.card_embed(), view=self.card_view)
        except discord.HTTPException:
            pass

    async def advance(self, *, from_end=False):
        async with self.lock:
            if from_end:
                prior = self.current
                if prior and self.loop == "track" and not self.force_next:
                    self.queue.appendleft(prior)
                elif prior and self.loop == "queue":
                    self.queue.append(prior)
                self.current = None
                self.force_next = False
            if self.current is not None:
                return
            if self.idle_task:
                self.idle_task.cancel()
                self.idle_task = None
            while self.queue:
                track = self.queue.popleft()
                self.current = track
                try:
                    if not self.vc:
                        return
                    await self.vc.play(track.audio, volume=self.volume)
                    await self.post_card()
                    return
                except Exception:
                    log.exception("Could not play %s", track.title)
                    self.current = None
            await self.clear_card()
            self.idle_task = asyncio.create_task(self._leave_when_idle())

    async def _leave_when_idle(self):
        try:
            await asyncio.sleep(config.MUSIC_IDLE_LEAVE)
            if not self.current and not self.queue:
                await self.cog.destroy(self.guild.id, message="Queue finished. Leaving the voice channel.")
        except asyncio.CancelledError:
            pass

    async def notify(self, embed):
        try:
            await self.text_channel.send(embed=embed)
        except discord.HTTPException:
            pass


class PlayerView(discord.ui.View):
    def __init__(self, player: GuildPlayer):
        super().__init__(timeout=None)
        self.player = player
        self.sync()

    def sync(self):
        vc = self.player.vc
        self.pause_btn.label = "Resume" if vc and vc.paused else "Pause"
        self.loop_btn.label = f"Loop: {self.player.loop.title()}"

    async def interaction_check(self, interaction):
        vc = self.player.vc
        voice = getattr(interaction.user, "voice", None)
        if not vc or not voice or voice.channel != vc.channel:
            await interaction.response.send_message(embed=ui.fail("Join my voice channel to use these controls."), ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Pause", style=discord.ButtonStyle.secondary)
    async def pause_btn(self, interaction, button):
        await self.player.vc.pause(not self.player.vc.paused)
        self.sync()
        await interaction.response.edit_message(embed=self.player.card_embed(), view=self)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary)
    async def skip_btn(self, interaction, button):
        await interaction.response.defer()
        self.player.force_next = True
        await self.player.vc.skip(force=True)

    @discord.ui.button(label="Loop: Off", style=discord.ButtonStyle.secondary)
    async def loop_btn(self, interaction, button):
        p = self.player
        p.loop = LOOP_MODES[(LOOP_MODES.index(p.loop) + 1) % len(LOOP_MODES)]
        self.sync()
        await interaction.response.edit_message(embed=p.card_embed(), view=self)

    @discord.ui.button(label="Shuffle", style=discord.ButtonStyle.secondary)
    async def shuffle_btn(self, interaction, button):
        q = list(self.player.queue)
        random.shuffle(q)
        self.player.queue = deque(q)
        await interaction.response.edit_message(embed=self.player.card_embed(), view=self)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger)
    async def stop_btn(self, interaction, button):
        await interaction.response.defer()
        await self.player.cog.destroy(interaction.guild_id, message="Playback stopped.")


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", requester, tracks: list[Track]):
        super().__init__(timeout=60)
        self.cog, self.requester, self.tracks = cog, requester, tracks
        for index in range(len(tracks)):
            button = discord.ui.Button(label=str(index + 1), style=discord.ButtonStyle.secondary)
            button.callback = self._pick(index)
            self.add_item(button)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message(embed=ui.fail("This search belongs to someone else."), ephemeral=True)
            return False
        return True

    def _pick(self, index):
        async def callback(interaction):
            await interaction.response.defer()
            try:
                result = await self.cog.enqueue(interaction.guild, interaction.user, interaction.channel, [self.tracks[index]])
            except UserError as exc:
                result = ui.fail(str(exc))
            await interaction.edit_original_response(embed=result, view=None)
            self.stop()
        return callback


class Music(commands.Cog, name="Music"):
    def __init__(self, bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self.empty_timers: dict[int, asyncio.Task] = {}

    async def cog_unload(self):
        for guild_id in list(self.players):
            await self.destroy(guild_id)

    @staticmethod
    def user_voice(member, guild):
        voice = getattr(member, "voice", None)
        if not voice or not voice.channel:
            raise UserError("Join a voice channel first.")
        perms = voice.channel.permissions_for(guild.me)
        if not (perms.connect and perms.speak):
            raise UserError("I need Connect and Speak permissions in that channel.")
        if guild.voice_client and guild.voice_client.channel != voice.channel:
            raise UserError("I'm already playing in another voice channel.")
        return voice.channel

    def get_player(self, interaction):
        player = self.players.get(interaction.guild_id)
        if not player or not player.vc or not (player.current or player.queue):
            raise UserError("Nothing is playing right now.")
        if self.user_voice(interaction.user, interaction.guild) != player.vc.channel:
            raise UserError("Join my voice channel first.")
        return player

    async def destroy(self, guild_id, message=None):
        p = self.players.pop(guild_id, None)
        timer = self.empty_timers.pop(guild_id, None)
        if timer:
            timer.cancel()
        if not p:
            return
        if p.idle_task:
            p.idle_task.cancel()
        await p.clear_card()
        if p.vc:
            try:
                await p.vc.disconnect()
            except Exception:
                log.exception("Could not disconnect Lavalink player")
        if message:
            await p.notify(ui.info(message))

    async def enqueue(self, guild, member, channel, tracks):
        voice = self.user_voice(member, guild)
        p = self.players.get(guild.id)
        if not p:
            if not getattr(self.bot, "lavalink_connected", False):
                raise UserError("Music server isn't connected. Ask the owner to check Render logs.")
            try:
                vc = await voice.connect(cls=wavelink.Player, self_deaf=True, timeout=30)
                vc.autoplay = wavelink.AutoPlayMode.disabled
            except Exception as exc:
                log.exception("Lavalink voice connect failed")
                raise UserError("I couldn't connect to the voice channel.") from exc
            p = self.players[guild.id] = GuildPlayer(self, guild, channel)
        room = config.MUSIC_MAX_QUEUE - len(p.queue)
        if room <= 0:
            raise UserError("The queue is full.")
        ahead = len(p.queue) + (1 if p.current else 0)
        tracks = tracks[:room]
        p.queue.extend(tracks)
        await p.advance()
        if len(tracks) == 1:
            t = tracks[0]
            status = "Starting now" if not ahead else f"Position {ahead + 1} in queue"
            return ui.card(f"{ui.small('ADDED TO QUEUE')}\n**[{clean(t.title)}]({t.webpage_url})**\n{clean(t.uploader, 60)} · {fmt_duration(t.duration)}\n{ui.small(status)}", thumbnail=t.thumbnail)
        return ui.card(f"{ui.small('PLAYLIST ADDED')}\n**{len(tracks)} tracks** queued")

    async def load(self, query, requester, source="auto", count=None):
        if not getattr(self.bot, "lavalink_connected", False):
            raise UserError("Lavalink isn't connected. Check the bot's environment variables.")
        source_enum = wavelink.TrackSource.SoundCloud if source == "soundcloud" else wavelink.TrackSource.YouTube
        try:
            results = await wavelink.Playable.search(query, source=source_enum)
        except Exception:
            if source != "auto" or URL_RE.match(query) or not config.MUSIC_SOUNDCLOUD_FALLBACK:
                raise
            results = await wavelink.Playable.search(query, source=wavelink.TrackSource.SoundCloud)
        if isinstance(results, wavelink.Playlist):
            playable = results.tracks
        else:
            playable = results
        if count is not None:
            playable = playable[:count]
        return [Track(audio=entry, requester=requester) for entry in playable]

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload):
        vc = payload.player
        if vc and (p := self.players.get(vc.guild.id)) and p.vc is vc:
            await p.advance(from_end=True)

    @commands.Cog.listener()
    async def on_wavelink_track_exception(self, payload: wavelink.TrackExceptionEventPayload):
        log.warning("Lavalink playback exception: %s", payload)
        vc = payload.player
        if vc and (p := self.players.get(vc.guild.id)):
            p.force_next = True
            try:
                await vc.skip(force=True)
            except Exception:
                log.exception("Lavalink skip after failed track")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        p = self.players.get(member.guild.id)
        if not p:
            return
        if member.id == self.bot.user.id and after.channel is None:
            await self.destroy(member.guild.id)
            return
        if not p.vc or not p.vc.channel:
            return
        humans = [m for m in p.vc.channel.members if not m.bot]
        task = self.empty_timers.pop(member.guild.id, None)
        if task:
            task.cancel()
        if not humans:
            self.empty_timers[member.guild.id] = asyncio.create_task(self.leave_if_empty(member.guild.id))

    async def leave_if_empty(self, guild_id):
        try:
            await asyncio.sleep(60)
            p = self.players.get(guild_id)
            if p and p.vc and not [m for m in p.vc.channel.members if not m.bot]:
                await self.destroy(guild_id, "Everyone left, so I left too.")
        except asyncio.CancelledError:
            pass

    @app_commands.command(name="play", description="Play a song or playlist from a search or link")
    @app_commands.describe(query="Song name or link", source="Where to search")
    @app_commands.choices(source=[app_commands.Choice(name="Automatic", value="auto"), app_commands.Choice(name="YouTube", value="youtube"), app_commands.Choice(name="SoundCloud", value="soundcloud")])
    @app_commands.guild_only()
    async def play(self, interaction: discord.Interaction, query: app_commands.Range[str, 1, 300], source: app_commands.Choice[str] | None = None):
        self.user_voice(interaction.user, interaction.guild)
        await interaction.response.defer()
        try:
            tracks = await self.load(query.strip(), interaction.user, source.value if source else "auto")
        except UserError:
            raise
        except Exception as exc:
            log.exception("Music search failed")
            raise UserError("Could not load this music. Try SoundCloud or another URL.") from exc
        if not tracks:
            raise UserError("No results found.")
        await interaction.edit_original_response(embed=await self.enqueue(interaction.guild, interaction.user, interaction.channel, tracks))

    @app_commands.command(name="search", description="Search and pick from the top 5 results")
    @app_commands.describe(query="What to search for", source="Where to search")
    @app_commands.choices(source=[app_commands.Choice(name="YouTube", value="youtube"), app_commands.Choice(name="SoundCloud", value="soundcloud")])
    @app_commands.guild_only()
    async def search(self, interaction: discord.Interaction, query: app_commands.Range[str, 1, 200], source: app_commands.Choice[str] | None = None):
        self.user_voice(interaction.user, interaction.guild)
        await interaction.response.defer()
        src = source.value if source else "youtube"
        try:
            tracks = await self.load(query.strip(), interaction.user, src, count=5)
        except Exception as exc:
            log.exception("Search failed")
            raise UserError("Could not search for tracks.") from exc
        if not tracks:
            raise UserError("No results found.")
        lines = [f"`{index}` [{clean(t.title, 70)}]({t.webpage_url})\n{ui.small(clean(t.uploader, 40) + ' · ' + fmt_duration(t.duration))}" for index, t in enumerate(tracks, 1)]
        view = SearchView(self, interaction.user, tracks)
        await interaction.edit_original_response(embed=ui.card("\n".join(lines), title=f'Results for "{query[:60]}"', footer=f"{src.title()} · pick within 60 seconds"), view=view)

    @app_commands.command(name="pause", description="Pause playback")
    @app_commands.guild_only()
    async def pause(self, interaction: discord.Interaction):
        p = self.get_player(interaction)
        if p.vc.paused:
            raise UserError("Already paused.")
        await p.vc.pause(True)
        await interaction.response.send_message(embed=ui.ok("Paused."))

    @app_commands.command(name="resume", description="Resume playback")
    @app_commands.guild_only()
    async def resume(self, interaction: discord.Interaction):
        p = self.get_player(interaction)
        if not p.vc.paused:
            raise UserError("Playback isn't paused.")
        await p.vc.pause(False)
        await interaction.response.send_message(embed=ui.ok("Resumed."))

    @app_commands.command(name="skip", description="Skip the current track")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction):
        p = self.get_player(interaction)
        p.force_next = True
        await p.vc.skip(force=True)
        await interaction.response.send_message(embed=ui.ok("Skipped."))

    @app_commands.command(name="stop", description="Stop playback and disconnect")
    @app_commands.guild_only()
    async def stop(self, interaction: discord.Interaction):
        self.get_player(interaction)
        await self.destroy(interaction.guild_id)
        await interaction.response.send_message(embed=ui.ok("Stopped and disconnected."))

    @app_commands.command(name="queue", description="Show upcoming tracks")
    @app_commands.guild_only()
    async def queue(self, interaction: discord.Interaction):
        p = self.players.get(interaction.guild_id)
        if not p or not (p.current or p.queue):
            raise UserError("The queue is empty.")
        lines = [f"{ui.small('PLAYING NOW')}\n**[{clean(p.current.title)}]({p.current.webpage_url})**"] if p.current else []
        lines += [f"`{i}.` [{clean(t.title, 60)}]({t.webpage_url}) `{fmt_duration(t.duration)}`" for i, t in enumerate(list(p.queue)[:10], 1)]
        await interaction.response.send_message(embed=ui.card("\n".join(lines), title="Queue", footer=f"{len(p.queue)} up next"))

    @app_commands.command(name="nowplaying", description="Show the current track with progress")
    @app_commands.guild_only()
    async def nowplaying(self, interaction: discord.Interaction):
        p = self.get_player(interaction)
        embed = p.card_embed()
        if p.current.duration:
            progress = min(19, int((p.vc.position / 1000) / p.current.duration * 20))
            embed.description += f"\n\n`{fmt_duration(p.vc.position / 1000)}` " + "━" * progress + "●" + "─" * (19 - progress) + f" `{fmt_duration(p.current.duration)}`"
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="volume", description="Set volume")
    @app_commands.describe(percent="1 to 100")
    @app_commands.guild_only()
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, 1, 100]):
        p = self.get_player(interaction)
        p.volume = percent
        await p.vc.set_volume(percent)
        await interaction.response.send_message(embed=ui.ok(f"Volume set to **{percent}%**."))

    @app_commands.command(name="loop", description="Set loop mode")
    @app_commands.choices(mode=[app_commands.Choice(name=m.title(), value=m) for m in LOOP_MODES])
    @app_commands.guild_only()
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str]):
        p = self.get_player(interaction)
        p.loop = mode.value
        await interaction.response.send_message(embed=ui.ok(f"Loop mode: **{mode.name}**."))

    @app_commands.command(name="shuffle", description="Shuffle upcoming tracks")
    @app_commands.guild_only()
    async def shuffle(self, interaction: discord.Interaction):
        p = self.get_player(interaction)
        if len(p.queue) < 2:
            raise UserError("Not enough tracks to shuffle.")
        tracks = list(p.queue)
        random.shuffle(tracks)
        p.queue = deque(tracks)
        await interaction.response.send_message(embed=ui.ok(f"Shuffled **{len(p.queue)}** tracks."))


async def setup(bot):
    await bot.add_cog(Music(bot))
