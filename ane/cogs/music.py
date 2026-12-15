"""Music: yt-dlp + FFmpeg, one player task per server, modern now-playing card with buttons."""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import shutil
import tempfile
import time
from collections import deque
from dataclasses import dataclass

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from .. import config, ui
from ..utils import UserError, ffmpeg_path, fmt_duration

log = logging.getLogger("ane.music")
print("MUSIC COG FILE LOADED")

URL_RE = re.compile(r"^https?://", re.I)
STREAM_TTL = 15 * 60  # re-resolve stream URLs older than this
FFMPEG_BEFORE = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
class _QuietLogger:
    """Keep yt-dlp from printing big error banners; failures are handled and logged by our own code."""

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): log.debug("yt-dlp: %s", msg)


YDL_BASE = {
    "logger": _QuietLogger(),
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "socket_timeout": 15,
    "cachedir": False,
}
LOOP_MODES = ("off", "track", "queue")

_cookie_copy: str | None = None


def _cookie_path() -> str | None:
    """Copy the (possibly read-only) cookies file to a writable temp file, once."""
    global _cookie_copy
    if _cookie_copy is None:
        src = config.YT_COOKIES_FILE
        if src and os.path.isfile(src):
            dst = os.path.join(tempfile.gettempdir(), "ane_yt_cookies.txt")
            shutil.copyfile(src, dst)
            _cookie_copy = dst
            log.info("Using YouTube cookies from %s", src)
        else:
            _cookie_copy = ""
            if src:
                log.warning("YT_COOKIES_FILE=%s does not exist", src)
    return _cookie_copy or None


def _ydl_opts(**extra) -> dict:
    opts = dict(YDL_BASE, **extra)
    if cookies := _cookie_path():
        opts["cookiefile"] = cookies
    if config.YT_PROXY:
        opts["proxy"] = config.YT_PROXY
    return opts


def is_bot_block(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "confirm you" in text and "bot" in text


def _clean(text: str, limit: int = 90) -> str:
    text = (text or "Unknown").replace("[", "(").replace("]", ")").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: int | None
    thumbnail: str | None
    uploader: str | None
    requester: discord.abc.User
    stream_url: str | None = None
    resolved_at: float = 0.0

    @classmethod
    def from_info(cls, info: dict, requester) -> "Track":
        full = "formats" in info or "requested_formats" in info
        return cls(
            title=info.get("title") or "Unknown",
            webpage_url=info.get("webpage_url") or info.get("url") or "",
            duration=int(info["duration"]) if info.get("duration") else None,
            thumbnail=info.get("thumbnail") or (info.get("thumbnails") or [{}])[-1].get("url"),
            uploader=info.get("uploader") or info.get("channel"),
            requester=requester,
            stream_url=info.get("url") if full else None,
            resolved_at=time.time() if full else 0.0,
        )

    async def ensure_stream(self) -> None:
        if self.stream_url and time.time() - self.resolved_at < STREAM_TTL:
            return

        def work() -> str:
            with yt_dlp.YoutubeDL(_ydl_opts()) as ydl:
                info = ydl.extract_info(self.webpage_url, download=False)
            return info["url"]

        self.stream_url = await asyncio.to_thread(work)
        self.resolved_at = time.time()


def _extract(target: str, opts: dict) -> dict | None:
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(target, download=False)


SOURCES = {"youtube": "ytsearch", "soundcloud": "scsearch"}


def _resolve_sync(query: str, requester, source: str = "auto") -> list[Track]:
    is_url = bool(URL_RE.match(query))
    opts = _ydl_opts()
    if is_url and ("list=" in query or "/playlist" in query or "/sets/" in query):
        opts.update(noplaylist=False, extract_flat="in_playlist", playlistend=config.MUSIC_MAX_QUEUE)

    if is_url:
        info = _extract(query, opts)
    elif source in SOURCES:
        info = _extract(f"{SOURCES[source]}1:{query}", opts)
    else:  # auto: YouTube first, SoundCloud if YouTube fails (e.g. datacenter IP block)
        try:
            info = _extract(f"ytsearch1:{query}", opts)
        except yt_dlp.utils.DownloadError as e:
            if not config.MUSIC_SOUNDCLOUD_FALLBACK:
                raise
            log.warning("YouTube failed (%s). Trying SoundCloud.", "bot check" if is_bot_block(e) else "error")
            info = _extract(f"scsearch1:{query}", _ydl_opts())
    if not info:
        return []
    entries = info.get("entries")
    if entries is None:
        return [Track.from_info(info, requester)]
    return [Track.from_info(e, requester) for e in entries if e]


def _search_sync(query: str, requester, source: str, count: int = 5) -> list[Track]:
    """Fast flat search (metadata only); the stream URL is resolved when the track actually plays."""
    info = _extract(f"{SOURCES[source]}{count}:{query}", _ydl_opts(extract_flat=True))
    entries = [e for e in (info or {}).get("entries") or [] if e and e.get("title")]
    return [Track.from_info(e, requester) for e in entries][:count]


class SearchView(discord.ui.View):
    """Pick one of the search results with a button. Only the person who searched can use it."""

    def __init__(self, cog: "Music", requester: discord.abc.User, tracks: list[Track]):
        super().__init__(timeout=60)
        self.cog, self.requester, self.tracks = cog, requester, tracks
        self.message: discord.Message | None = None
        for i in range(len(tracks)):
            btn = discord.ui.Button(label=str(i + 1), style=discord.ButtonStyle.secondary)
            btn.callback = self._pick(i)
            self.add_item(btn)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message(
                embed=ui.fail("This menu belongs to someone else. Run /search yourself."), ephemeral=True)
            return False
        return True

    def _pick(self, index: int):
        async def callback(interaction: discord.Interaction):
            await interaction.response.defer()
            try:
                embed = await self.cog._enqueue(interaction.guild, interaction.user, interaction.channel,
                                                [self.tracks[index]])
            except UserError as e:
                embed = ui.fail(str(e))
            await interaction.edit_original_response(embed=embed, view=None)
            self.stop()
        return callback

    async def _cancel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(embed=ui.info("Search cancelled."), view=None)
        self.stop()

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(embed=ui.info("Search expired."), view=None)
            except discord.HTTPException:
                pass


class PlayerView(discord.ui.View):
    def __init__(self, player: "GuildPlayer"):
        super().__init__(timeout=None)
        self.player = player
        self.sync()

    def sync(self) -> None:
        vc = self.player.guild.voice_client
        self.pause_btn.label = "Resume" if vc and vc.is_paused() else "Pause"
        self.loop_btn.label = f"Loop: {self.player.loop.title()}"
        self.loop_btn.style = discord.ButtonStyle.primary if self.player.loop != "off" else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vc = interaction.guild.voice_client if interaction.guild else None
        user_vc = interaction.user.voice.channel if getattr(interaction.user, "voice", None) else None
        if not vc or user_vc != vc.channel:
            await interaction.response.send_message(
                embed=ui.fail("Join my voice channel to use these controls."), ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Pause", style=discord.ButtonStyle.secondary)
    async def pause_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.player.toggle_pause()
        self.sync()
        await interaction.response.edit_message(embed=self.player.card_embed(), view=self)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary)
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self.player.skip()

    @discord.ui.button(label="Loop: Off", style=discord.ButtonStyle.secondary)
    async def loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.player.loop = LOOP_MODES[(LOOP_MODES.index(self.player.loop) + 1) % 3]
        self.sync()
        await interaction.response.edit_message(embed=self.player.card_embed(), view=self)

    @discord.ui.button(label="Shuffle", style=discord.ButtonStyle.secondary)
    async def shuffle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.player.shuffle()
        await interaction.response.edit_message(embed=self.player.card_embed(), view=self)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await self.player.cog.destroy(interaction.guild_id, message="Playback stopped.")


class GuildPlayer:
    def __init__(self, cog: "Music", guild: discord.Guild, text_channel: discord.abc.Messageable):
        self.cog, self.guild, self.text_channel = cog, guild, text_channel
        self.queue: deque[Track] = deque()
        self.current: Track | None = None
        self.loop = "off"
        self.volume = 0.5
        self.wakeup = asyncio.Event()
        self.song_done = asyncio.Event()
        self.started_at = 0.0
        self.paused_at: float | None = None
        self.card: discord.Message | None = None
        self.card_view: PlayerView | None = None
        self._force_next = False
        print("CREATING PLAYER TASK FOR", guild.id)
        self.task = asyncio.create_task(self._run(), name=f"player-{guild.id}")

    # ---------- controls ----------
    @property
    def vc(self) -> discord.VoiceClient | None:
        return self.guild.voice_client  # type: ignore[return-value]

    @property
    def elapsed(self) -> float:
        if not self.current:
            return 0.0
        end = self.paused_at or time.monotonic()
        return max(0.0, end - self.started_at)

    def toggle_pause(self) -> bool:
        vc = self.vc
        if not vc:
            return False
        if vc.is_paused():
            vc.resume()
            if self.paused_at:
                self.started_at += time.monotonic() - self.paused_at
            self.paused_at = None
            return False
        vc.pause()
        self.paused_at = time.monotonic()
        return True

    def skip(self) -> None:
        self._force_next = True
        if self.vc:
            self.vc.stop()

    def shuffle(self) -> None:
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)

    def set_volume(self, value: float) -> None:
        self.volume = value
        vc = self.vc
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = value

    # ---------- player loop ----------
    async def _run(self) -> None:
        print("PLAYER TASK STARTED")
        loop = asyncio.get_running_loop()
        try:
            print("PLAYER TASK STARTED")
            while True:
                self.song_done.clear()
                if self.loop == "track" and self.current and not self._force_next:
                    track = self.current
                else:
                    if self.loop == "queue" and self.current:
                        self.queue.append(self.current)
                    self.current = None
                    while not self.queue:
                        self.wakeup.clear()
                        try:
                            await asyncio.wait_for(self.wakeup.wait(), config.MUSIC_IDLE_LEAVE)
                        except asyncio.TimeoutError:
                            await self.cog.destroy(self.guild.id, message="Queue finished. Leaving the voice channel.")
                            return
                    track = self.queue.popleft()
                    print("QUEUE POPPED:", track.title)
                self._force_next = False
                self.current = track
                print("CURRENT TRACK SET:", track.title)

                vc = self.vc
                if vc is None:
                    return
                try:
                    await track.ensure_stream()
                    await self.notify(
                        ui.info(
                            f"DEBUG\n\n"
                            f"URL Exists: {track.stream_url is not None}\n"
                            f"Length: {len(track.stream_url) if track.stream_url else 0}\n"
                            f"StartsWithHTTP: {str(track.stream_url).startswith('http')}"
                        )
                    )
                    source = discord.PCMVolumeTransformer(
                        discord.FFmpegPCMAudio(
                            track.stream_url,
                            executable=ffmpeg_path(),
                            before_options=FFMPEG_BEFORE,
                            options="-vn",
                        ),
                        volume=self.volume,
                    )
                except Exception as e:
                    print("\n" + "=" * 60)
                    print("MUSIC PLAYBACK ERROR")
                    print("Track:", track.title)
                    print("URL:", track.webpage_url)
                    print("Stream URL:", track.stream_url)
                    print("Exception:", repr(e))
                    print("=" * 60 + "\n")

                    log.exception("Could not start %s", track.webpage_url)

                    await self.notify(
                        ui.fail(
                            f"Could not play **{_clean(track.title)}**. Skipping it."
                        )
                    )
                    self.current = None
                    continue

                def after(err: Exception | None) -> None:
                    if err:
                        log.error("Player error: %s", err)
                    loop.call_soon_threadsafe(self.song_done.set)

                vc.play(source, after=after)
                await self.notify(
                    ui.info(
                        f"DEBUG\n"
                        f"is_playing={vc.is_playing()}"
                    )
                )
                print("IS PLAYING:", vc.is_playing())
                self.started_at, self.paused_at = time.monotonic(), None
                await self.post_card()
                print("POSTED NOW PLAYING CARD")
                await self.song_done.wait()
                await self.clear_card()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Player task crashed in guild %s", self.guild.id)
            await self.cog.destroy(self.guild.id)

    # ---------- card ----------
    def card_embed(self) -> discord.Embed:
        t = self.current
        if not t:
            return ui.info("Nothing is playing.")
        vc = self.vc
        state = "PAUSED" if vc and vc.is_paused() else "NOW PLAYING"
        desc = f"{ui.small(state)}\n### [{_clean(t.title)}]({t.webpage_url})\n{_clean(t.uploader or 'Unknown artist', 60)}"
        if self.queue:
            desc += f"\n\n{ui.small('Next: ' + _clean(self.queue[0].title, 70))}"
        footer = (
            f"{fmt_duration(t.duration)}  ·  Requested by {t.requester.display_name}  ·  "
            f"Volume {int(self.volume * 100)}%"
        )
        return ui.card(desc, color=ui.ACCENT, thumbnail=t.thumbnail, footer=footer)

    async def post_card(self) -> None:
        try:
            self.card_view = PlayerView(self)
            self.card = await self.text_channel.send(embed=self.card_embed(), view=self.card_view)
        except discord.HTTPException:
            self.card = None

    async def clear_card(self) -> None:
        if self.card_view:
            self.card_view.stop()
        if self.card:
            try:
                await self.card.edit(view=None)
            except discord.HTTPException:
                pass
        self.card = self.card_view = None

    async def notify(self, embed: discord.Embed) -> None:
        try:
            await self.text_channel.send(embed=embed)
        except discord.HTTPException:
            pass


class Music(commands.Cog, name="Music"):
    def __init__(self, bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self.empty_timers: dict[int, asyncio.Task] = {}
        self._extract_sem = asyncio.Semaphore(3)

    async def cog_unload(self) -> None:
        for gid in list(self.players):
            await self.destroy(gid)

    # ---------- helpers ----------
    async def destroy(self, guild_id: int, message: str | None = None) -> None:
        player = self.players.pop(guild_id, None)
        timer = self.empty_timers.pop(guild_id, None)
        if timer:
            timer.cancel()
        if not player:
            return
        if asyncio.current_task() is not player.task:
            player.task.cancel()
        await player.clear_card()
        vc = player.vc
        if vc:
            vc.stop()
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass
        if message:
            await player.notify(ui.info(message))

    @staticmethod
    def _user_vc(interaction: discord.Interaction) -> discord.VoiceChannel | discord.StageChannel:
        voice = getattr(interaction.user, "voice", None)
        if not voice or not voice.channel:
            raise UserError("Join a voice channel first.")
        return voice.channel

    def _player(self, interaction: discord.Interaction) -> GuildPlayer:
        player = self.players.get(interaction.guild_id)
        if not player or not (player.current or player.queue):
            raise UserError("Nothing is playing right now.")
        if self._user_vc(interaction) != player.vc.channel:  # type: ignore[union-attr]
            raise UserError("Join my voice channel first.")
        return player

    # ---------- events ----------
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before, after) -> None:
        guild = member.guild
        player = self.players.get(guild.id)
        if not player:
            return
        if member.id == self.bot.user.id:
            if after.channel is None:
                await self.destroy(guild.id)
            return
        vc = guild.voice_client
        if not vc or not vc.channel:
            return
        humans = [m for m in vc.channel.members if not m.bot]
        timer = self.empty_timers.get(guild.id)
        if humans and timer:
            timer.cancel()
            self.empty_timers.pop(guild.id, None)
        elif not humans and not timer:
            self.empty_timers[guild.id] = asyncio.create_task(self._leave_if_empty(guild.id))

    async def _leave_if_empty(self, guild_id: int) -> None:
        await asyncio.sleep(60)
        self.empty_timers.pop(guild_id, None)
        player = self.players.get(guild_id)
        if player and player.vc and not [m for m in player.vc.channel.members if not m.bot]:
            await self.destroy(guild_id, message="Everyone left, so I left too.")

    # ---------- commands ----------
    # ---------- shared helpers ----------
    def _voice_for(self, member: discord.Member, guild: discord.Guild):
        voice = getattr(member, "voice", None)
        if not voice or not voice.channel:
            raise UserError("Join a voice channel first.")
        user_vc = voice.channel
        perms = user_vc.permissions_for(guild.me)
        if not (perms.connect and perms.speak):
            raise UserError("I need **Connect** and **Speak** permissions in that voice channel.")
        if guild.voice_client and guild.voice_client.channel != user_vc:
            raise UserError("I'm already playing in another voice channel.")
        return user_vc

    async def _enqueue(self, guild: discord.Guild, member: discord.Member, channel, tracks: list[Track]) -> discord.Embed:
        """Join voice if needed, queue the tracks and return the confirmation card."""
        user_vc = self._voice_for(member, guild)
        player = self.players.get(guild.id)
        if player is None:
            try:
                if not guild.voice_client:
                    await user_vc.connect(self_deaf=True, timeout=20)
            except Exception:
                log.exception("Voice connect failed in guild %s", guild.id)
                raise UserError("I couldn't join that voice channel. The owner can check the logs for the reason.")
            player = self.players[guild.id] = GuildPlayer(self, guild, channel)
        elif player.vc is None:
            await self.destroy(guild.id)
            raise UserError("The voice connection dropped. Please run the command again.")

        room = config.MUSIC_MAX_QUEUE - len(player.queue)
        if room <= 0:
            raise UserError(f"The queue is full ({config.MUSIC_MAX_QUEUE} tracks).")
        ahead = len(player.queue) + (1 if player.current else 0)
        tracks = tracks[:room]
        player.queue.extend(tracks)
        player.wakeup.set()

        if len(tracks) == 1:
            t = tracks[0]
            where = "Starting now" if ahead == 0 else f"Position {ahead + 1} in queue"
            return ui.card(
                f"{ui.small('ADDED TO QUEUE')}\n**[{_clean(t.title)}]({t.webpage_url})**\n"
                f"{_clean(t.uploader or '', 60)}  ·  {fmt_duration(t.duration)}\n{ui.small(where)}",
                thumbnail=t.thumbnail,
            )
        total = sum(t.duration or 0 for t in tracks)
        return ui.card(f"{ui.small('PLAYLIST ADDED')}\n**{len(tracks)} tracks** queued  ·  {fmt_duration(total)}")

    @staticmethod
    def _explain(e: Exception) -> UserError:
        if is_bot_block(e):
            return UserError(
                "YouTube is blocking my server right now. Try `/search` with source **SoundCloud**, "
                "or paste a SoundCloud link."
            )
        return UserError("I couldn't load that. Try a different link or search term.")

    # ---------- commands ----------
    @app_commands.command(name="play", description="Play a song or playlist from a search or link")
    @app_commands.describe(query="Song name or link (YouTube, SoundCloud and more)",
                           source="Where to search when you type a name (links ignore this)")
    @app_commands.choices(source=[
        app_commands.Choice(name="Automatic (YouTube, then SoundCloud)", value="auto"),
        app_commands.Choice(name="YouTube", value="youtube"),
        app_commands.Choice(name="SoundCloud", value="soundcloud"),
    ])
    @app_commands.guild_only()
    async def play(self, interaction: discord.Interaction, query: app_commands.Range[str, 1, 300],
                   source: app_commands.Choice[str] | None = None):
        self._voice_for(interaction.user, interaction.guild)  # fail early, before searching
        await interaction.response.defer()
        try:
            async with self._extract_sem:
                tracks = await asyncio.to_thread(
                    _resolve_sync, query.strip(), interaction.user, source.value if source else "auto")
        except Exception as e:
            log.exception("resolve failed for %r", query)
            raise self._explain(e)
        if not tracks:
            raise UserError("No results found.")
        embed = await self._enqueue(interaction.guild, interaction.user, interaction.channel, tracks)
        await interaction.edit_original_response(embed=embed)

    @app_commands.command(name="search", description="Search and pick from the top 5 results")
    @app_commands.describe(query="What to search for", source="Where to search (default YouTube)")
    @app_commands.choices(source=[
        app_commands.Choice(name="YouTube", value="youtube"),
        app_commands.Choice(name="SoundCloud", value="soundcloud"),
    ])
    @app_commands.guild_only()
    async def search(self, interaction: discord.Interaction, query: app_commands.Range[str, 1, 200],
                     source: app_commands.Choice[str] | None = None):
        self._voice_for(interaction.user, interaction.guild)
        src = source.value if source else "youtube"
        await interaction.response.defer()
        try:
            async with self._extract_sem:
                tracks = await asyncio.to_thread(_search_sync, query.strip(), interaction.user, src)
        except Exception as e:
            log.exception("search failed for %r", query)
            raise self._explain(e)
        if not tracks:
            raise UserError("No results found.")
        lines = [
            f"`{i}`  [{_clean(t.title, 70)}]({t.webpage_url})\n{ui.small(_clean(t.uploader or 'Unknown', 40) + '  ·  ' + fmt_duration(t.duration))}"
            for i, t in enumerate(tracks, 1)
        ]
        embed = ui.card("\n".join(lines), title=f"Results for \"{query[:60]}\"", color=ui.ACCENT,
                        footer=f"{src.title()}  ·  pick a number within 60 seconds")
        view = SearchView(self, interaction.user, tracks)
        await interaction.edit_original_response(embed=embed, view=view)
        view.message = await interaction.original_response()

    @app_commands.command(name="pause", description="Pause playback")
    @app_commands.guild_only()
    async def pause(self, interaction: discord.Interaction):
        p = self._player(interaction)
        if p.vc.is_paused():  # type: ignore[union-attr]
            raise UserError("Already paused.")
        p.toggle_pause()
        await interaction.response.send_message(embed=ui.ok("Paused."))

    @app_commands.command(name="resume", description="Resume playback")
    @app_commands.guild_only()
    async def resume(self, interaction: discord.Interaction):
        p = self._player(interaction)
        if not p.vc.is_paused():  # type: ignore[union-attr]
            raise UserError("Playback isn't paused.")
        p.toggle_pause()
        await interaction.response.send_message(embed=ui.ok("Resumed."))

    @app_commands.command(name="skip", description="Skip the current track")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction):
        p = self._player(interaction)
        title = _clean(p.current.title) if p.current else "track"
        p.skip()
        await interaction.response.send_message(embed=ui.ok(f"Skipped **{title}**."))

    @app_commands.command(name="stop", description="Stop playback, clear the queue and leave")
    @app_commands.guild_only()
    async def stop(self, interaction: discord.Interaction):
        self._player(interaction)
        await interaction.response.send_message(embed=ui.ok("Stopped and disconnected."))
        await self.destroy(interaction.guild_id)

    @app_commands.command(name="queue", description="Show the upcoming tracks")
    @app_commands.guild_only()
    async def queue(self, interaction: discord.Interaction):
        p = self.players.get(interaction.guild_id)
        if not p or not (p.current or p.queue):
            raise UserError("The queue is empty.")
        lines = []
        if p.current:
            lines.append(f"{ui.small('PLAYING NOW')}\n**[{_clean(p.current.title, 70)}]({p.current.webpage_url})**\n")
        for i, t in enumerate(list(p.queue)[:10], 1):
            lines.append(f"`{i}.` [{_clean(t.title, 60)}]({t.webpage_url})  `{fmt_duration(t.duration)}`")
        if len(p.queue) > 10:
            lines.append(ui.small(f"and {len(p.queue) - 10} more"))
        total = sum(t.duration or 0 for t in p.queue)
        embed = ui.card("\n".join(lines), title="Queue", footer=f"{len(p.queue)} up next  ·  {fmt_duration(total)} remaining")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="nowplaying", description="Show the current track with progress")
    @app_commands.guild_only()
    async def nowplaying(self, interaction: discord.Interaction):
        p = self.players.get(interaction.guild_id)
        if not p or not p.current:
            raise UserError("Nothing is playing right now.")
        t = p.current
        embed = p.card_embed()
        if t.duration:
            width = 20
            pos = min(width - 1, int(p.elapsed / t.duration * width))
            bar = "━" * pos + "●" + "─" * (width - pos - 1)
            embed.description += f"\n\n`{fmt_duration(p.elapsed)}` {bar} `{fmt_duration(t.duration)}`"
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="volume", description="Set the playback volume")
    @app_commands.describe(percent="1 to 100")
    @app_commands.guild_only()
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, 1, 100]):
        p = self._player(interaction)
        p.set_volume(percent / 100)
        await interaction.response.send_message(embed=ui.ok(f"Volume set to **{percent}%**."))

    @app_commands.command(name="loop", description="Set the loop mode")
    @app_commands.describe(mode="What to repeat")
    @app_commands.choices(mode=[app_commands.Choice(name=m.title(), value=m) for m in LOOP_MODES])
    @app_commands.guild_only()
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str]):
        p = self._player(interaction)
        p.loop = mode.value
        await interaction.response.send_message(embed=ui.ok(f"Loop mode: **{mode.name}**."))

    @app_commands.command(name="shuffle", description="Shuffle the upcoming tracks")
    @app_commands.guild_only()
    async def shuffle(self, interaction: discord.Interaction):
        p = self._player(interaction)
        if len(p.queue) < 2:
            raise UserError("Not enough tracks in the queue to shuffle.")
        p.shuffle()
        await interaction.response.send_message(embed=ui.ok(f"Shuffled **{len(p.queue)}** tracks."))


async def setup(bot):
    await bot.add_cog(Music(bot))
