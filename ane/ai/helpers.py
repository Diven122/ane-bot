"""Shared wrapper so every feature talks to Gemini the same way."""
from __future__ import annotations

import logging

from ..utils import UserError
from .gemini import GeminiError

log = logging.getLogger("ane.ai")

FRIENDLY = {
    "quota": "I'm getting too many requests right now. Give me a moment and try again.",
    "blocked": "I can't help with that one.",
    "auth": "My AI connection is not configured correctly. Please tell the bot owner.",
    "unavailable": "My brain is temporarily unreachable. Try again in a bit.",
    "empty": "I drew a blank. Could you rephrase that?",
    "bad_request": "Something is off with my AI setup. Please tell the bot owner.",
}


async def ask_ai(bot, system: str, contents: list[dict], *, max_tokens: int = 1024, temperature: float = 0.9) -> str:
    try:
        text = await bot.gemini.generate(system, contents, max_tokens=max_tokens, temperature=temperature)
        bot.store.count_ai_call()
        return text
    except GeminiError as e:
        bot.store.count_ai_call(error=True)
        if e.kind not in ("blocked", "empty"):
            log.warning("Gemini error (%s): %s", e.kind, e)
        raise UserError(FRIENDLY.get(e.kind, FRIENDLY["unavailable"]))
