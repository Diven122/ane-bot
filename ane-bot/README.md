# Ane — Discord bot with AI, music and moderation

Python 3.10+ · discord.py 2.x · Gemini API · yt-dlp

```
main.py                  entry point
ane/
  bot.py                 bot core, error handling, command sync
  config.py              all settings (from .env)
  store.py               JSON persistence (per-server files, debounced atomic writes)
  ui.py                  visual style (flat cards, no emoji)
  utils.py               helpers
  ai/gemini.py           Gemini REST client
  cogs/
    ai_chat.py           Ane: channels, mentions, memory, /ane commands
    music.py             player, queue, now-playing card with buttons
    moderation.py        kick/ban/timeout/warn/purge/lock/modlog ...
    utility.py           help, ping, serverinfo, userinfo, avatar
    maintenance.py       automatic cleanup loop
    dev.py               developer-only /dev commands
data/                    created at runtime (git-ignored)
```

## 1. Setup (Windows)

1. Create the app at https://discord.com/developers/applications → **Bot** tab:
   copy the token, and enable **Message Content Intent** (required for Ane to read messages).
2. Get a Gemini key at https://aistudio.google.com/apikey
3. In the project folder:
   ```powershell
   py -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env
   ```
4. Fill `.env`: `DISCORD_TOKEN`, `GEMINI_API_KEY`, `OWNER_IDS` (your user ID), `DEV_GUILD_ID` (your test server ID).
   Turn on Developer Mode in Discord to copy IDs.
5. Invite the bot: Developer Portal → OAuth2 → URL Generator → scopes `bot` + `applications.commands`,
   permissions: View Channels, Send Messages, Embed Links, Read Message History, Connect, Speak,
   Kick/Ban/Moderate Members, Manage Messages, Manage Channels.
6. Run: `python main.py`

FFmpeg is bundled through `imageio-ffmpeg`, so you do not have to install it. If you have your own, set `FFMPEG_PATH`.

## 2. How Ane works

* **Always-on channels:** an admin runs `/ane channel add #channel`. Ane replies to everyone there.
  Start a message with `//` to talk without triggering her.
* **Mentions:** `@Ane hello` works in any channel (admins can disable with `/ane mentions false`).
  Replying to one of her messages also counts. `/ane ask` works anywhere too.
* **Short-term context:** the last few messages per channel are kept in RAM and expire after 20 minutes.
* **Long-term memory (per server):** `data/guilds/<server_id>.json`. Ane adds a hidden tag when someone shares a
  harmless durable fact (hobbies, preferred name...). The bot strips the tag and saves the fact, so it costs
  **zero extra API calls**. Users can view with `/ane memory` and erase with `/ane forget`.
* **Per-server personality:** `/ane persona text:"Speak like a calm librarian"`.

Memory is isolated per server: what Ane learns in one server is never used in another.

## 3. Developer commands (only in `DEV_GUILD_ID`, only `OWNER_IDS`)

| Command | What it does |
|---|---|
| `/dev stats` | uptime, RAM, CPU, servers, AI calls today, files in RAM, disk usage |
| `/dev guilds` | biggest servers |
| `/dev cleanup` | run the auto-cleanup now and show the report |
| `/dev memory guild_id [user_id]` | inspect what Ane stored |
| `/dev forget guild_id user_id` | delete one user's memory |
| `/dev block user\|server id` / `unblock` / `blocklist` | global blacklist (can also leave the server) |
| `/dev leave guild_id` | leave a server |
| `/dev model name` | switch Gemini model live (persisted) |
| `/dev reload cog` / `/dev sync` / `/dev flush` | hot reload code, re-sync commands, write data now |

## 4. Optimization and automatic cleanup

* No member list download, no message cache, only the intents it needs.
* Per-server JSON files are loaded lazily, written **debounced and atomically**, and unloaded from RAM after 30 min idle.
* Cleanup runs every `CLEANUP_EVERY_HOURS` (default 6) and removes:
  users inactive for `MEMORY_USER_TTL_DAYS` (60), facts older than `MEMORY_FACT_TTL_DAYS` (180),
  warnings older than `WARNING_TTL_DAYS` (365), data of servers the bot left (after 30 days),
  expired chat contexts, cooldown entries and idle RAM caches. Facts per user are capped (`AI_MAX_FACTS_PER_USER`).
* Gemini calls: per-user cooldown, concurrency limit, request queue cap, retries with backoff.
* Music: one player task per server, stream URLs resolved lazily, auto-leave when idle (120 s) or alone (60 s).

## 5. Things to know

* **Music and hosting:** YouTube often blocks datacenter IPs. It usually works from a home PC or some VPSs,
  but may fail on Render/other cloud hosts. Keep `yt-dlp` updated (`pip install -U yt-dlp`). Spotify links are not supported.
  If you need rock-solid music on a cloud host, the usual fix is a Lavalink server.
* **Hosting on Render:** run it as a *Background Worker* (`python main.py`). The disk is wiped on every deploy unless
  you attach a persistent disk and point `DATA_DIR` to it, otherwise Ane's memory resets.
* **Models:** `GEMINI_MODEL` defaults to `gemini-flash-latest`. Change it in `.env` or live with `/dev model`.
  The free tier has low rate limits, which is why the cooldown and queue exist.
* Never commit `.env` (already in `.gitignore`). Reset your tokens if they ever leak.
