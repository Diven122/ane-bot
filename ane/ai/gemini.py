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
    def __init__(self, session: aiohttp.ClientSession, api_key: str, model: str,
                 fallback: str = "", timeout: float = 20):
        self.session = session
        self.api_key = api_key
        self.model = model
        self.fallback = fallback
        self.timeout = timeout
        self.thinking_off = True  # ask for no "thinking" (faster); auto-disabled if the model rejects it

    async def generate(self, system: str, contents: list[dict], *, max_tokens: int = 1024,
                       temperature: float = 0.9) -> str:
        if not self.api_key:
            raise GeminiError("auth", "GEMINI_API_KEY is not set")
        try:
            return await self._call(self.model, system, contents, max_tokens, temperature)
        except GeminiError as e:
            if self.fallback and self.fallback != self.model and e.kind in ("unavailable", "quota"):
                log.warning("Primary model failed (%s). Trying fallback %s", e.kind, self.fallback)
                return await self._call(self.fallback, system, contents, max_tokens, temperature)
            raise

    async def _call(self, model: str, system: str, contents: list[dict], max_tokens: int,
                    temperature: float) -> str:
        headers = {"x-goog-api-key": self.api_key, "content-type": "application/json"}
        url = BASE_URL.format(model=model)
        last: GeminiError | None = None

        for attempt in range(3):
            gen_cfg: dict = {"temperature": temperature, "maxOutputTokens": max_tokens}
            if self.thinking_off:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": contents,
                "generationConfig": gen_cfg,
            }
            try:
                async with self.session.post(
                    url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=self.timeout)
                ) as resp:
                    if resp.status == 200:
                        return self._extract(await resp.json())
                    text = (await resp.text())[:400]
                    if resp.status in (401, 403):
                        raise GeminiError("auth", text)
                    if resp.status == 400 and self.thinking_off and "thinking" in text.lower():
                        log.warning("Model rejects thinkingConfig; disabling it. (%s)", text[:120])
                        self.thinking_off = False
                        continue  # retry immediately without it
                    if resp.status == 429:
                        last = GeminiError("quota", text)
                    elif resp.status in (500, 502, 503, 504):
                        last = GeminiError("unavailable", text)
                    else:
                        raise GeminiError("bad_request", f"{resp.status}: {text}")
            except asyncio.TimeoutError:
                # a stalled request will most likely stall again: fail fast so the fallback can take over
                raise GeminiError("unavailable", f"timeout after {self.timeout:.0f}s on {model}")
            except aiohttp.ClientError as e:
                last = GeminiError("unavailable", str(e))
            if attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))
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
