"""Bounded, metadata-only tracing for Telegram request and reply paths."""

from __future__ import annotations

import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)
Route = Literal["business", "control"]


@dataclass(frozen=True, slots=True)
class RequestTrace:
    route: Route
    ref: str

    def mark(self, stage: str) -> None:
        # Only constant internal stage labels and a random per-request reference.
        # JsonFormatter supplies the UTC timestamp. No Telegram IDs or payloads.
        logger.info(
            "Userbot request",
            extra={"request_ref": self.ref, "request_route": self.route, "request_stage": stage},
        )


def mark(trace: RequestTrace | None, stage: str) -> None:
    if trace is not None:
        trace.mark(stage)


class RequestTraces:
    def __init__(self) -> None:
        self._recent: dict[Route, deque[float]] = {
            "business": deque(maxlen=120),
            "control": deque(maxlen=30),
        }

    def begin(self, route: Route) -> RequestTrace | None:
        times = self._recent[route]
        now = time.monotonic()
        if len(times) == times.maxlen and now - times[0] < 60:
            return None
        times.append(now)
        trace = RequestTrace(route, secrets.token_hex(8))
        trace.mark("received")
        return trace
