"""Long-running Telegram userbot plus official Business Bot integration."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from abdulloh_assistant.auto_reply import AutoReplyState
from abdulloh_assistant.business_bot import TelegramBusinessBot
from abdulloh_assistant.configuration.logging_setup import configure_logging
from abdulloh_assistant.configuration.settings import get_settings
from abdulloh_assistant.database.session import (
    check_database,
    create_engine,
    create_session_factory,
)
from abdulloh_assistant.reminders import PendingReplyReminder, ReplyReminderManager
from abdulloh_assistant.reply_memory import ReplyMemory
from abdulloh_assistant.reply_provider import OllamaProvider
from abdulloh_assistant.security.crypto import SecretBox
from abdulloh_assistant.security.session_store import EncryptedSessionStore

logger = logging.getLogger(__name__)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    store = EncryptedSessionStore(
        settings.session_file,
        SecretBox(settings.session_encryption_key.get_secret_value()),
    )
    session_string = store.load()
    if not session_string:
        raise RuntimeError(
            "No encrypted Telegram session. Run abdulloh-assistant-auth locally first."
        )

    engine = create_engine(settings.database_url.get_secret_value())
    business_bot: TelegramBusinessBot | None = None
    try:
        health = await check_database(engine, timeout_seconds=30.0)
        if not health.ok:
            raise RuntimeError(f"Database unavailable: {health.error}")

        sessions = create_session_factory(engine)
        auto_state = AutoReplyState(
            sessions,
            default_enabled=settings.auto_reply_enabled,
            owner_telegram_id=settings.owner_telegram_id,
        )
        await auto_state.load()

        client = TelegramClient(
            StringSession(session_string),
            settings.telegram_api_id,
            settings.telegram_api_hash.get_secret_value(),
            connection_retries=None,
            retry_delay=2,
            auto_reconnect=True,
            flood_sleep_threshold=60,
        )
        try:
            await client.connect()
            if not await client.is_user_authorized():
                store.delete()
                raise PermissionError("Telegram session expired; authorize again locally")

            me = await client.get_me()
            if me is None or me.id != settings.owner_telegram_id:
                store.delete()
                raise PermissionError("Telegram session does not match OWNER_TELEGRAM_ID")

            logger.info("Telegram account connected", extra={"owner_id": me.id})

            if settings.bot_token is not None:
                provider = None
                if settings.private_ai_confirmed and settings.private_ai_url:
                    try:
                        provider = OllamaProvider(
                            settings.private_ai_url,
                            settings.private_ai_model,
                            settings.private_ai_token.get_secret_value()
                            if settings.private_ai_token else "",
                        )
                    except ValueError:
                        logger.warning("Private AI is misconfigured; auto-replies are inactive")
                business_bot = TelegramBusinessBot(
                    settings.bot_token.get_secret_value(),
                    settings.owner_telegram_id,
                    settings.reply_reminder_delay_seconds,
                    auto_state,
                    memory=ReplyMemory(
                        settings.data_dir / "private_reply" / "state.sqlite3",
                        settings.session_encryption_key.get_secret_value(),
                    ),
                    provider=provider,
                )
                await business_bot.start()
            else:
                logger.warning(
                    "BOT_TOKEN is not configured; Secretary Mode auto-replies are unavailable"
                )

            async def send_saved_message_reminder(reminder: PendingReplyReminder) -> None:
                minutes = max(1, round(settings.reply_reminder_delay_seconds / 60))
                contact = reminder.sender_name
                if reminder.username:
                    contact += f" (@{reminder.username})"
                message = (
                    f"⏰ Javobsiz xabar: {minutes} daqiqa bo‘ldi.\n"
                    f"Suhbatdosh: {contact}\n"
                    f"Chat ID: {reminder.chat_id}\n"
                    f"Oxirgi xabar ID: {reminder.last_message_id}\n\n"
                    "Javob berish uchun Telegram’dagi shu shaxsiy chatni oching."
                )
                await client.send_message("me", message)

            reminder_manager = ReplyReminderManager(
                settings.reply_reminder_delay_seconds,
                send_saved_message_reminder,
            )

            @client.on(events.NewMessage(incoming=True))
            async def incoming_private_message(event: events.NewMessage.Event) -> None:
                if not settings.reply_reminders_enabled or not event.is_private:
                    return
                if event.chat_id is None or event.sender_id is None:
                    return
                if event.sender_id == event.chat_id == settings.owner_telegram_id:
                    return

                sender = await event.get_sender()
                if sender is None or bool(getattr(sender, "bot", False)):
                    return

                first_name = str(getattr(sender, "first_name", "") or "")
                last_name = str(getattr(sender, "last_name", "") or "")
                sender_name = " ".join(part for part in (first_name, last_name) if part)
                username = getattr(sender, "username", None)
                reminder_manager.schedule(
                    chat_id=event.chat_id,
                    sender_name=sender_name or "Telegram foydalanuvchisi",
                    username=str(username) if username else None,
                    message_id=event.id,
                )

            @client.on(events.NewMessage(outgoing=True))
            async def owner_replied(event: events.NewMessage.Event) -> None:
                if event.is_private and event.chat_id is not None:
                    reminder_manager.cancel(event.chat_id)
                    if business_bot is not None:
                        business_bot.reply_manager.cancel(event.chat_id)

            @client.on(events.MessageEdited(outgoing=True))
            async def owner_edited_message(event: events.MessageEdited.Event) -> None:
                if event.is_private and event.chat_id is not None:
                    reminder_manager.cancel(event.chat_id)
                    if business_bot is not None:
                        business_bot.reply_manager.cancel(event.chat_id)

            @client.on(events.NewMessage(outgoing=True, pattern=r"^/auto(?:\s|$)"))
            async def auto_command(event: events.NewMessage.Event) -> None:
                if (event.sender_id != settings.owner_telegram_id
                        or event.chat_id != settings.owner_telegram_id):
                    return
                parts = (event.raw_text or "").strip().split()
                action = parts[1].lower() if len(parts) > 1 else "status"
                if action == "on":
                    await auto_state.set_enabled(True)
                    reply = "Avtomatik javob YOQILDI. Kechikish: 3 daqiqa."
                elif action == "off":
                    await auto_state.set_enabled(False)
                    if business_bot is not None:
                        business_bot.reply_manager.clear()
                    reply = "Avtomatik javob O‘CHIRILDI. Kutilayotgan javoblar bekor qilindi."
                elif action == "status":
                    status = "ON" if auto_state.is_enabled() else "OFF"
                    connection = "ulangan" if business_bot is not None else "ulanmagan"
                    ai_status = (
                        "Xususiy AI manzili sozlangan (ulanish hali tasdiqlanmagan)"
                        if business_bot is not None and business_bot.ai_configured
                        else "Xususiy AI ulanmagan; avtomatik javoblar yuborilmaydi"
                    )
                    reply = (
                        f"Automatic replies: {status}. "
                        f"Secretary bot: {connection}. {ai_status}. Delay: 3 min."
                    )
                else:
                    reply = "Buyruqlar: /auto on, /auto off, /auto status"
                await event.reply(reply)

            @client.on(events.NewMessage(outgoing=True, pattern=r"^/status$"))
            async def status_handler(event: events.NewMessage.Event) -> None:
                if event.sender_id == event.chat_id == settings.owner_telegram_id:
                    auto_status = "ON" if auto_state.is_enabled() else "OFF"
                    bot_status = "connected" if business_bot is not None else "not configured"
                    reminder_state = (
                        f"ON ({settings.reply_reminder_delay_seconds // 60} min)"
                        if settings.reply_reminders_enabled
                        else "OFF"
                    )
                    await event.reply(
                        "Abdulloh Assistant: online.\n"
                        f"Automatic replies: {auto_status}.\n"
                        f"Secretary bot: {bot_status}.\n"
                        f"Saved Messages reminders: {reminder_state}."
                    )

            @client.on(events.NewMessage(outgoing=True, pattern=r"^/sync$"))
            async def sync_handler(event: events.NewMessage.Event) -> None:
                if event.sender_id == event.chat_id == settings.owner_telegram_id:
                    await event.reply("History sync is not enabled yet. No messages were sent.")

            logger.info(
                "Abdulloh Assistant running",
                extra={
                    "business_bot_configured": business_bot is not None,
                    "auto_reply_enabled": auto_state.is_enabled(),
                    "reply_reminders_enabled": settings.reply_reminders_enabled,
                    "reply_delay_seconds": settings.reply_reminder_delay_seconds,
                },
            )
            try:
                await client.run_until_disconnected()
            finally:
                reminder_manager.close()
                if business_bot is not None:
                    await business_bot.close()
        finally:
            if client.is_connected():
                await client.disconnect()
    finally:
        await engine.dispose()


def main() -> None:
    get_settings()
    root = Path.cwd()
    alembic_cfg = Config(str(root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(alembic_cfg, "head")
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Shutdown requested")


if __name__ == "__main__":
    main()
