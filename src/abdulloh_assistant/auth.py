"""One-time interactive Telegram authorization; stores only an encrypted session."""
from __future__ import annotations
import asyncio
import getpass
from telethon import TelegramClient
from telethon.sessions import StringSession
from abdulloh_assistant.configuration.settings import get_settings
from abdulloh_assistant.security.crypto import SecretBox
from abdulloh_assistant.security.session_store import EncryptedSessionStore

async def authorize() -> None:
    settings = get_settings()
    store = EncryptedSessionStore(settings.session_file, SecretBox(settings.session_encryption_key.get_secret_value()))
    client = TelegramClient(StringSession(), settings.telegram_api_id, settings.telegram_api_hash.get_secret_value())
    await client.connect()
    try:
        if not await client.is_user_authorized():
            phone = input("Telegram phone number (international format): ").strip()
            await client.send_code_request(phone)
            code = getpass.getpass("Telegram login code: ").strip()
            try:
                await client.sign_in(phone=phone, code=code)
            except Exception as exc:
                if type(exc).__name__ != "SessionPasswordNeededError":
                    raise
                await client.sign_in(password=getpass.getpass("Telegram 2FA password: "))
        me = await client.get_me()
        if me is None or me.id != settings.owner_telegram_id:
            raise PermissionError("Telegram account does not match OWNER_TELEGRAM_ID")
        store.save(client.session.save())
        print("Authorized. Encrypted session saved to:", settings.session_file)
    finally:
        await client.disconnect()

def main() -> None:
    asyncio.run(authorize())

if __name__ == "__main__":
    main()