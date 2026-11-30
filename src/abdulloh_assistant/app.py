"""Long-running Telegram userbot process."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from abdulloh_assistant.configuration.logging_setup import configure_logging
from abdulloh_assistant.configuration.settings import get_settings
from abdulloh_assistant.database.session import check_database, create_engine
from abdulloh_assistant.security.crypto import SecretBox
from abdulloh_assistant.security.session_store import EncryptedSessionStore

logger = logging.getLogger(__name__)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.auto_reply_enabled:
        raise RuntimeError("Automatic replies are forbidden")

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
    try:
        health = await check_database(engine, timeout_seconds=30.0)
        if not health.ok:
            raise RuntimeError(f"Database unavailable: {health.error}")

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

            @client.on(events.NewMessage(outgoing=True, pattern=r"^/status$"))
            async def status_handler(event: events.NewMessage.Event) -> None:
                if event.sender_id == settings.owner_telegram_id:
                    await event.reply("Abdulloh Assistant: online. Automatic replies: OFF.")

            @client.on(events.NewMessage(outgoing=True, pattern=r"^/sync$"))
            async def sync_handler(event: events.NewMessage.Event) -> None:
                if event.sender_id == settings.owner_telegram_id:
                    await event.reply("History sync is not enabled yet. No messages were sent.")

            logger.info("Userbot running; automatic replies are disabled")
            await client.run_until_disconnected()
        finally:
            if client.is_connected():
                await client.disconnect()
    finally:
        await engine.dispose()


def main() -> None:
    get_settings()
    root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(alembic_cfg, "head")
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Shutdown requested")


if __name__ == "__main__":
    main()
