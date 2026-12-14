"""JSON decisions from one operator-controlled Ollama server. Never fall back."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from abdulloh_assistant.reply_policy import PROMPT, Decision, parse_decision


class ProviderUnavailable(RuntimeError):
    pass


class OllamaProvider:
    def __init__(self, origin: str, model: str, token: str = "") -> None:
        parsed = urlsplit(origin)
        if (
            not parsed.hostname or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path not in ("", "/")
            or not (
                parsed.scheme == "https" and token
                or parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
            )
            or not re.fullmatch(r"[\w./:-]{1,100}", model, flags=re.ASCII)
        ):
            raise ValueError("Ollama requires loopback HTTP or authenticated private HTTPS")
        self._url = URL(origin) / "api" / "chat"
        self._model = model
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._capacity = asyncio.Semaphore(2)

    async def decide(
        self, session: aiohttp.ClientSession, history: list[dict[str, str]],
        *, older_notes: list[dict[str, str]] | None = None,
    ) -> Decision:
        context: object = history
        if older_notes:
            context = {"recent_dialogue": history, "older_unverified_excerpts": older_notes}
        output = await self._complete(session, [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ])
        return parse_decision(output)

    async def check(self, session: aiohttp.ClientSession) -> bool:
        # This payload contains no data from Telegram, local memory, or the owner.
        output = await self._complete(session, [
            {
                "role": "system",
                "content": "Synthetic health check: return action skip and empty text.",
            },
            {"role": "user", "content": "SELF_TEST_SYNTHETIC"},
        ])
        return parse_decision(output) == Decision("skip")

    async def _complete(
        self, session: aiohttp.ClientSession, messages: list[dict[str, str]],
    ) -> str:
        body = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": {
                "type": "object",
                "properties": {
                    "action": {"enum": ["reply", "skip", "review"]},
                    "text": {"type": "string"},
                },
                "required": ["action", "text"],
                "additionalProperties": False,
            },
            "options": {"temperature": 0.35, "num_predict": 180},
        }
        try:
            async with asyncio.timeout(25), self._capacity, session.post(
                self._url, json=body, headers=self._headers, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise ProviderUnavailable(f"AI HTTP {response.status}")
                raw = bytearray()
                async for part in response.content.iter_chunked(4096):
                    raw.extend(part)
                    if len(raw) > 32768:
                        raise ProviderUnavailable("Oversize AI response")
                result = json.loads(raw)
            if result.get("done") is not True or result.get("done_reason") != "stop":
                raise ValueError("incomplete result")
            content = result["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("invalid completion content")
            return content
        except (aiohttp.ClientError, TimeoutError, ValueError, AttributeError, TypeError, KeyError):
            raise ProviderUnavailable("AI response unavailable") from None
