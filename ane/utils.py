from __future__ import annotations

import re
import shutil

from discord import app_commands

from . import config


class UserError(app_commands.AppCommandError):
    """An error whose message is safe to show to the user."""


_DUR = re.compile(r"(\d+)\s*([smhdw])", re.I)
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> int:
    """'1h30m' -> 5400 seconds. Raises UserError when invalid."""
    text = text.strip().lower()
    parts = _DUR.findall(text)
    if not parts or _DUR.sub("", text).strip():
        raise UserError("Use a duration like `10m`, `2h`, `1d` or `1h30m`.")
    return sum(int(n) * _UNIT[u] for n, u in parts)


def fmt_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "live"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def human_seconds(seconds: int) -> str:
    out = []
    for label, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            n, seconds = divmod(seconds, size)
            out.append(f"{n}{label}")
    return " ".join(out) or "0s"


def chunk_text(text: str, limit: int = 1900) -> list[str]:
    """Split text for Discord, preferring paragraph/line boundaries."""
    text = text.strip()
    chunks: list[str] = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(". ", 0, limit))
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


def ffmpeg_path() -> str:
    """Explicit path -> system ffmpeg -> bundled binary from imageio-ffmpeg."""
    if config.FFMPEG_PATH:
        return config.FFMPEG_PATH
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"
