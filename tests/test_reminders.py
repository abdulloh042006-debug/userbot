import asyncio

import pytest

from abdulloh_assistant.reminders import PendingReplyReminder, ReplyReminderManager


@pytest.mark.asyncio
async def test_incoming_message_is_reminded_after_delay():
    sent: list[PendingReplyReminder] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        sent.append(reminder)

    manager = ReplyReminderManager(0.02, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username="ali_test",
        message_id=45,
    )
    await asyncio.sleep(0.04)

    assert len(sent) == 1
    assert sent[0].chat_id == 123
    assert sent[0].sender_name == "Ali"
    assert sent[0].username == "ali_test"
    assert sent[0].last_message_id == 45
    assert manager.pending_chat_ids == frozenset()
    manager.close()


@pytest.mark.asyncio
async def test_new_incoming_message_resets_timer_and_keeps_latest_message():
    sent: list[PendingReplyReminder] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        sent.append(reminder)

    manager = ReplyReminderManager(0.04, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=45,
    )
    await asyncio.sleep(0.025)
    manager.schedule(
        chat_id=123,
        sender_name="Ali Q.",
        username="ali_test",
        message_id=46,
    )
    await asyncio.sleep(0.025)

    assert sent == []
    await asyncio.sleep(0.03)
    assert len(sent) == 1
    assert sent[0].last_message_id == 46
    assert sent[0].sender_name == "Ali Q."
    manager.close()


@pytest.mark.asyncio
async def test_owner_reply_cancels_timer_and_allows_future_reminder():
    sent: list[PendingReplyReminder] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        sent.append(reminder)

    manager = ReplyReminderManager(0.025, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=45,
    )
    await asyncio.sleep(0.005)
    manager.cancel(123)
    await asyncio.sleep(0.03)
    assert sent == []

    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=46,
    )
    await asyncio.sleep(0.04)
    assert len(sent) == 1
    assert sent[0].last_message_id == 46
    manager.close()


@pytest.mark.asyncio
async def test_only_one_reminder_per_chat_until_owner_replies():
    sent: list[PendingReplyReminder] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        sent.append(reminder)

    manager = ReplyReminderManager(0.01, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=45,
    )
    await asyncio.sleep(0.02)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=46,
    )
    await asyncio.sleep(0.02)
    assert len(sent) == 1

    manager.cancel(123)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=47,
    )
    await asyncio.sleep(0.02)
    assert len(sent) == 2
    assert sent[-1].last_message_id == 47
    manager.close()


@pytest.mark.asyncio
async def test_close_cancels_all_pending_tasks():
    sent: list[PendingReplyReminder] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        sent.append(reminder)

    manager = ReplyReminderManager(0.02, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=45,
    )
    manager.close()
    await asyncio.sleep(0.03)

    assert sent == []
    assert manager.pending_chat_ids == frozenset()


@pytest.mark.asyncio
async def test_callback_failure_does_not_crash_future_reminders(caplog):
    sent: list[int] = []

    async def notify(reminder: PendingReplyReminder) -> None:
        if reminder.last_message_id == 45:
            raise RuntimeError("temporary send failure")
        sent.append(reminder.last_message_id)

    manager = ReplyReminderManager(0.01, notify)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=45,
    )
    await asyncio.sleep(0.02)
    manager.schedule(
        chat_id=123,
        sender_name="Ali",
        username=None,
        message_id=46,
    )
    await asyncio.sleep(0.02)

    assert sent == [46]
    assert "Could not send a private-chat reply reminder" in caplog.text
    manager.close()


def test_manager_rejects_non_positive_delay():
    async def notify(reminder: PendingReplyReminder) -> None:
        return None

    with pytest.raises(ValueError, match="positive"):
        ReplyReminderManager(0, notify)
