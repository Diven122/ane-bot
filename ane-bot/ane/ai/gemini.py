"""Minimal async Gemini REST client (no SDK -> fewer dependencies to break)."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

log = logging.getLogger("ane.gemini")
BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(Exception):
    def __init__(self, kind: str, message: str = ""):
        super().__init__(message or kind)
        self.kind = kind  # "quota" | "blocked" | "auth" | "unavailable" | "empty" | "bad_request"


class Gemini:
    def __init__(self, session: aiohttp.ClientSession, api_key: str, model: str):
        self.session = session
        self.api_key = api_key
        self.model = model

    async def generate(
        self,
        system: str,
        contents: list[dict],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.9,
    ) -> str:
        if not self.api_key:
            raise GeminiError("auth", "GEMINI_API_KEY is not set")

        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        }
        headers = {"x-goog-api-key": self.api_key, "content-type": "application/json"}
        url = BASE_URL.format(model=self.model)

        last: GeminiError | None = None
        for attempt in range(3):
            try:
                async with self.session.post(
                    url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    if resp.status == 200:
                        return self._extract(await resp.json())
                    text = (await resp.text())[:300]
                    if resp.status in (401, 403):
                        raise GeminiError("auth", text)
                    if resp.status == 429:
                        last = GeminiError("quota", text)
                    elif resp.status in (500, 502, 503, 504):
                        last = GeminiError("unavailable", text)
                    else:
                        raise GeminiError("bad_request", f"{resp.status}: {text}")
            except asyncio.TimeoutError:
                last = GeminiError("unavailable", "timeout")
            except aiohttp.ClientError as e:
                last = GeminiError("unavailable", str(e))
            await asyncio.sleep(1.5 * (attempt + 1))
        raise last or GeminiError("unavailable")

    @staticmethod
    def _extract(data: dict) -> str:
        if data.get("promptFeedback", {}).get("blockReason"):
            raise GeminiError("blocked")
        cands = data.get("candidates") or []
        if not cands:
            raise GeminiError("empty")
        cand = cands[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if not text:
            raise GeminiError("blocked" if cand.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT") else "empty")
        return text
