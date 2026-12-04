import asyncio

import pytest

from abdulloh_assistant.auto_reply import (
    DelayedAutoReplyManager,
    PendingAutoReply,
    compose_basic_reply,
)


def pending(chat_id: int, message_id: int, text: str = "Salom") -> PendingAutoReply:
    return PendingAutoReply(
        connection_id="connection-1",
        chat_id=chat_id,
        message_id=message_id,
        sender_name="Ali",
        sender_username="ali_test",
        text=text,
    )


@pytest.mark.asyncio
async def test_business_message_is_replied_to_after_delay():
    sent: list[PendingAutoReply] = []

    async def send(item: PendingAutoReply) -> None:
        sent.append(item)

    manager = DelayedAutoReplyManager(0.02, send, lambda: True)
    manager.schedule(pending(123, 45))
    await asyncio.sleep(0.04)

    assert sent == [pending(123, 45)]
    assert manager.pending_chat_ids == frozenset()
    manager.close()


@pytest.mark.asyncio
async def test_new_message_resets_three_minute_window():
    sent: list[PendingAutoReply] = []

    async def send(item: PendingAutoReply) -> None:
        sent.append(item)

    manager = DelayedAutoReplyManager(0.04, send, lambda: True)
    manager.schedule(pending(123, 45))
    await asyncio.sleep(0.025)
    manager.schedule(pending(123, 46, "Yana bir savolim bor?"))
    await asyncio.sleep(0.025)

    assert sent == []
    await asyncio.sleep(0.03)
    assert sent == [pending(123, 46, "Yana bir savolim bor?")]
    manager.close()


@pytest.mark.asyncio
async def test_owner_reply_cancels_pending_business_auto_reply():
    sent: list[PendingAutoReply] = []

    async def send(item: PendingAutoReply) -> None:
        sent.append(item)

    manager = DelayedAutoReplyManager(0.03, send, lambda: True)
    manager.schedule(pending(123, 45))
    await asyncio.sleep(0.01)
    manager.cancel(123)
    await asyncio.sleep(0.04)

    assert sent == []
    assert manager.pending_chat_ids == frozenset()
    manager.close()


@pytest.mark.asyncio
async def test_auto_off_prevents_scheduling_and_cancels_waiting_reply():
    sent: list[PendingAutoReply] = []
    state = {"enabled": True}

    async def send(item: PendingAutoReply) -> None:
        sent.append(item)

    manager = DelayedAutoReplyManager(0.03, send, lambda: state["enabled"])
    manager.schedule(pending(123, 45))
    state["enabled"] = False
    manager.schedule(pending(456, 46))
    await asyncio.sleep(0.04)

    assert sent == []
    assert manager.pending_chat_ids == frozenset()
    manager.close()


@pytest.mark.asyncio
async def test_disconnected_business_connection_cancels_its_pending_replies():
    sent: list[PendingAutoReply] = []

    async def send(item: PendingAutoReply) -> None:
        sent.append(item)

    manager = DelayedAutoReplyManager(0.03, send, lambda: True)
    manager.schedule(pending(123, 45))
    manager.cancel_connection("connection-1")
    await asyncio.sleep(0.04)

    assert sent == []
    manager.close()


def test_basic_reply_is_local_and_contextual():
    assert "Va alaykum assalom" in compose_basic_reply("Assalomu alaykum")
    assert "Savolingizni oldim" in compose_basic_reply("Qachon kelasiz?")
    assert "Xabaringizni oldim" in compose_basic_reply("Rahmat")
