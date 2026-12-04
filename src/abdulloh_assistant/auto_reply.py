"""Debounced business auto-replies and persistent owner-controlled state."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from abdulloh_assistant.database.models import SystemState

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PendingAutoReply:
    connection_id: str
    chat_id: int
    message_id: int
    sender_name: str
    sender_username: str | None
    text: str


ReplyCallback = Callable[[PendingAutoReply], Awaitable[None]]
EnabledCallback = Callable[[], bool]


class DelayedAutoReplyManager:
    """Send one reply after a quiet period; reset on new incoming messages."""

    def __init__(
        self,
        delay_seconds: float,
        send_reply: ReplyCallback,
        is_enabled: EnabledCallback,
    ) -> None:
        if delay_seconds <= 0:
            raise ValueError("delay_seconds must be positive")
        self._delay_seconds = delay_seconds
        self._send_reply = send_reply
        self._is_enabled = is_enabled
        self._pending: dict[int, tuple[PendingAutoReply, asyncio.Task[None]]] = {}
        self._closed = False

    @property
    def pending_chat_ids(self) -> frozenset[int]:
        return frozenset(self._pending)

    def schedule(self, item: PendingAutoReply, *, delay_seconds: float | None = None) -> None:
        if self._closed or not self._is_enabled():
            return
        previous = self._pending.pop(item.chat_id, None)
        if previous is not None:
            previous[1].cancel()
        delay = self._delay_seconds if delay_seconds is None else max(0.0, delay_seconds)
        task = asyncio.create_task(self._deliver(item, delay))
        self._pending[item.chat_id] = (item, task)

    def cancel(self, chat_id: int) -> None:
        pending = self._pending.pop(chat_id, None)
        if pending is not None:
            pending[1].cancel()

    def cancel_connection(self, connection_id: str) -> None:
        for chat_id, (item, task) in tuple(self._pending.items()):
            if item.connection_id == connection_id:
                self._pending.pop(chat_id, None)
                task.cancel()

    def cancel_if_deleted(self, chat_id: int, message_ids: set[int]) -> None:
        pending = self._pending.get(chat_id)
        if pending is not None and pending[0].message_id in message_ids:
            self.cancel(chat_id)

    def clear(self) -> None:
        for _, task in self._pending.values():
            task.cancel()
        self._pending.clear()

    def close(self) -> None:
        self._closed = True
        self.clear()

    async def _deliver(self, item: PendingAutoReply, delay: float) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(delay)
            pending = self._pending.get(item.chat_id)
            if (
                self._closed
                or pending is None
                or pending[1] is not current
                or not self._is_enabled()
            ):
                return
            self._pending.pop(item.chat_id, None)
            await self._send_reply(item)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Business auto-reply failed",
                extra={"chat_id": item.chat_id, "message_id": item.message_id},
            )
        finally:
            pending = self._pending.get(item.chat_id)
            if pending is not None and pending[1] is current:
                self._pending.pop(item.chat_id, None)


class AutoReplyState:
    """Persist the ON/OFF switch in the existing system_state table."""

    KEY = "auto_reply_enabled"

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        default_enabled: bool,
        owner_telegram_id: int,
    ) -> None:
        self._sessions = sessions
        self._enabled = default_enabled
        self._owner_telegram_id = owner_telegram_id

    def is_enabled(self) -> bool:
        return self._enabled

    async def load(self) -> bool:
        async with self._sessions() as session:
            row = await session.get(SystemState, self.KEY)
            if row is None:
                session.add(
                    SystemState(
                        key=self.KEY,
                        value=self._enabled,
                        updated_by=self._owner_telegram_id,
                    )
                )
                await session.commit()
            elif isinstance(row.value, bool):
                self._enabled = row.value
        return self._enabled

    async def set_enabled(self, enabled: bool) -> bool:
        async with self._sessions() as session:
            row = await session.get(SystemState, self.KEY)
            if row is None:
                session.add(
                    SystemState(
                        key=self.KEY,
                        value=enabled,
                        updated_by=self._owner_telegram_id,
                    )
                )
            else:
                row.value = enabled
                row.updated_by = self._owner_telegram_id
            await session.commit()
        self._enabled = enabled
        return self._enabled


def compose_basic_reply(text: str) -> str:
    """Private, local-only fallback; no conversation text leaves Telegram."""
    normalised = " ".join(text.casefold().split())
    if any(
        greeting in normalised
        for greeting in ("assalomu alaykum", "assalom", "salom", "hello", "hi ")
    ):
        return (
            "Va alaykum assalom! Xabaringizni oldim. "
            "Hozir biroz bandman, imkon topishim bilan javob yozaman."
        )
    if "?" in normalised:
        return (
            "Savolingizni oldim. Hozir biroz bandman, "
            "bo‘shaganimda batafsil javob beraman."
        )
    return "Xabaringizni oldim. Hozir biroz bandman, bo‘shaganimda albatta yozaman."
