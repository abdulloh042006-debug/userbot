"""Application entry point for the personal Telegram userbot."""
from __future__ import annotations
import asyncio
import getpass
import logging
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from abdulloh_assistant.configuration.logging_setup import configure_logging
from abdulloh_assistant.configuration.settings import get_settings
from abdulloh_assistant.database.session import check_database, create_engine
from abdulloh_assistant.security.crypto import SecretBox
from abdulloh_assistant.security.session_store import EncryptedSessionStore
from abdulloh_assistant.security.redaction import register_secret

logger = logging.getLogger(__name__)

async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.auto_reply_enabled:
        raise RuntimeError("Automatic replies are forbidden")
    engine = create_engine(settings.database_url.get_secret_value())
    health = await check_database(engine)
    if not health.ok:
        await engine.dispose()
        raise RuntimeError(f"Database unavailable: {health.error}")
    store = EncryptedSessionStore(settings.session_file, SecretBox(settings.session_encryption_key.get_secret_value()))
    session_string = store.load()
    client = TelegramClient(StringSession(session_string or ""), settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(), connection_retries=None,
        retry_delay=2, auto_reconnect=True, flood_sleep_threshold=60)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            phone = input("Telegram phone number (international format): ").strip()
            await client.send_code_request(phone)
            code = getpass.getpass("Telegram login code: ").strip()
            try:
                await client.sign_in(phone=phone, code=code)
            except Exception as exc:
                if type(exc).__name__ != "SessionPasswordNeededError":
                    raise
                password = getpass.getpass("Telegram 2FA password: ")
                register_secret(password)
                await client.sign_in(password=password)
        me = await client.get_me()
        if me is None or me.id != settings.owner_telegram_id:
            await client.disconnect()
            store.delete()
            raise PermissionError("Authenticated Telegram account does not match OWNER_TELEGRAM_ID")
        store.save(client.session.save())
        logger.info("Telegram account authorized", extra={"owner_id": me.id})

        @client.on(events.NewMessage(outgoing=True, pattern=r"^/status$"))
        async def status_handler(event):
            if event.sender_id == settings.owner_telegram_id:
                await event.reply("Abdulloh Assistant: online. Automatic replies: OFF.")

        @client.on(events.NewMessage(outgoing=True, pattern=r"^/sync$"))
        async def sync_handler(event):
            if event.sender_id == settings.owner_telegram_id:
                await event.reply("Sync moduli hali yoqilmagan. Hech qanday xabar yuborilmadi.")

        logger.info("Userbot is running; automatic replies are disabled")
        await client.run_until_disconnected()
    finally:
        if client.is_connected():
            await client.disconnect()
        await engine.dispose()

def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Shutdown requested")

if __name__ == "__main__":
    main()
