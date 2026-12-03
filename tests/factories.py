from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from abdulloh_assistant.database.models import Dialog, Message, TelegramAccount


async def make_account(session: AsyncSession, user_id: int = 777000111) -> TelegramAccount:
    account = TelegramAccount(telegram_user_id=user_id, username="owner")
    session.add(account)
    await session.flush()
    return account


async def make_dialog(
    session: AsyncSession,
    account: TelegramAccount,
    peer_id: int = 1001,
    dialog_type: str = "private",
) -> Dialog:
    dialog = Dialog(
        account_id=account.id, telegram_peer_id=peer_id, dialog_type=dialog_type, title="t"
    )
    session.add(dialog)
    await session.flush()
    return dialog


def make_message(dialog: Dialog, message_id: int = 1, text: str | None = "hi") -> Message:
    return Message(
        dialog_id=dialog.id,
        telegram_message_id=message_id,
        sender_id=42,
        sent_at=datetime(2026, 1, 1, tzinfo=UTC),
        text=text,
    )
