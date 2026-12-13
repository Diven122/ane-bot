"""Tiny HTTP server so the bot can run as a Render *web service*.

Render injects a PORT variable for web services and expects something to answer on it.
Point an uptime monitor (e.g. UptimeRobot, every 5 minutes) at  https://<your-app>.onrender.com/health
"""
from __future__ import annotations

import logging

from aiohttp import web

log = logging.getLogger("ane.keepalive")


async def start_keepalive(bot, port: int) -> web.AppRunner:
    async def health(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "ready": bot.is_ready(), "servers": len(bot.guilds)})

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Keep-alive server listening on port %d", port)
    return runner
