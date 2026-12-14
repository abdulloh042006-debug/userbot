"""Debounced business auto-replies and persistent owner-controlled state."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from abdulloh_assistant.database.models import SystemState
from abdulloh_assistant.request_trace import RequestTrace, mark

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PendingAutoReply:
    connection_id: str
    chat_id: int
    message_id: int
    sender_name: str
    sender_username: str | None
    text: str
    trace: RequestTrace | None = None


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
            mark(item.trace, "not_scheduled")
            return
        if len(self._pending) >= 128 and item.chat_id not in self._pending:
            mark(item.trace, "queue_full")
            return
        previous = self._pending.pop(item.chat_id, None)
        if previous is not None:
            mark(previous[0].trace, "superseded")
            previous[1].cancel()
        delay = self._delay_seconds if delay_seconds is None else max(0.0, delay_seconds)
        task = asyncio.create_task(self._deliver(item, delay))
        self._pending[item.chat_id] = (item, task)
        mark(item.trace, "scheduled")

    def cancel(self, chat_id: int) -> None:
        pending = self._pending.pop(chat_id, None)
        if pending is not None:
            mark(pending[0].trace, "cancelled")
            pending[1].cancel()

    def cancel_connection(self, connection_id: str) -> None:
        for chat_id, (item, task) in tuple(self._pending.items()):
            if item.connection_id == connection_id:
                self._pending.pop(chat_id, None)
                mark(item.trace, "cancelled")
                task.cancel()

    def cancel_if_deleted(self, chat_id: int, message_ids: set[int]) -> None:
        pending = self._pending.get(chat_id)
        if pending is not None and pending[0].message_id in message_ids:
            self.cancel(chat_id)

    def clear(self) -> None:
        for item, task in self._pending.values():
            mark(item.trace, "cancelled")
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
                mark(item.trace, "not_delivered")
                return
            # Keep pending while generating so an owner reply can cancel in-flight AI.
            await self._send_reply(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mark(item.trace, "reply_failed")
            logger.warning("Business auto-reply failed: %s", type(exc).__name__)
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


