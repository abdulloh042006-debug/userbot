"""Delayed reminders for private chats that have not received an owner reply.

This module does not read message contents, call an AI provider, or send replies to
contacts. It only schedules a one-time note to the owner's Saved Messages.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PendingReplyReminder:
    chat_id: int
    sender_name: str
    username: str | None
    last_message_id: int


ReminderCallback = Callable[[PendingReplyReminder], Awaitable[None]]


class ReplyReminderManager:
    """Debounce incoming DMs and notify the owner once after a quiet period.

    A new incoming message resets the timer. Any outgoing message in that private
    conversation cancels the timer and clears the notification latch. Once a
    reminder is sent, further incoming messages do not create repeated reminders
    until the owner replies.
    """

    def __init__(self, delay_seconds: float, notify: ReminderCallback) -> None:
        if delay_seconds <= 0:
            raise ValueError("delay_seconds must be positive")
        self._delay_seconds = delay_seconds
        self._notify = notify
        self._pending: dict[int, asyncio.Task[None]] = {}
        self._notified: set[int] = set()
        self._closed = False

    @property
    def pending_chat_ids(self) -> frozenset[int]:
        """Expose pending IDs for tests and diagnostics, never message contents."""
        return frozenset(self._pending)

    def schedule(
        self,
        *,
        chat_id: int,
        sender_name: str,
        username: str | None,
        message_id: int,
    ) -> None:
        """Start or reset the quiet-period timer for one private chat."""
        if self._closed or chat_id in self._notified:
            return

        previous = self._pending.pop(chat_id, None)
        if previous is not None:
            previous.cancel()

        reminder = PendingReplyReminder(
            chat_id=chat_id,
            sender_name=_clean_label(sender_name),
            username=_clean_username(username),
            last_message_id=message_id,
        )
        task = asyncio.create_task(self._wait_and_notify(reminder))
        self._pending[chat_id] = task

    def cancel(self, chat_id: int) -> None:
        """Cancel the reminder after the owner sends a message in that chat."""
        task = self._pending.pop(chat_id, None)
        if task is not None:
            task.cancel()
        self._notified.discard(chat_id)

    def close(self) -> None:
        """Cancel outstanding timers during a clean application shutdown."""
        self._closed = True
        tasks = tuple(self._pending.values())
        self._pending.clear()
        for task in tasks:
            task.cancel()

    async def _wait_and_notify(self, reminder: PendingReplyReminder) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(self._delay_seconds)
            if self._closed or self._pending.get(reminder.chat_id) is not current:
                return

            self._pending.pop(reminder.chat_id, None)
            self._notified.add(reminder.chat_id)
            await self._notify(reminder)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A transient Telegram send failure should not crash the userbot.
            self._notified.discard(reminder.chat_id)
            logger.exception(
                "Could not send a private-chat reply reminder",
                extra={"chat_id": reminder.chat_id},
            )
        finally:
            if self._pending.get(reminder.chat_id) is current:
                self._pending.pop(reminder.chat_id, None)


def _clean_label(value: str) -> str:
    cleaned = " ".join(value.replace("\n", " ").replace("\r", " ").split())
    return cleaned[:100] or "Noma'lum kontakt"


def _clean_username(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = "".join(ch for ch in value if ch.isascii() and (ch.isalnum() or ch == "_"))
    return cleaned[:64] or None
