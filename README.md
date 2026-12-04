# Abdulloh Assistant

Personal Telegram assistant on the owner's own Telegram account using Telethon/MTProto.

**Safety invariant:** automatic replies to contacts and unsolicited outbound messaging are disabled. The application refuses to start if AUTO_REPLY_ENABLED=true. Private-chat reminders send a note only to the owner's Saved Messages.

## Implementation status

| Area | State |
|---|---|
| Configuration, timezone helpers and redacting JSON logs | implemented |
| Encrypted Telethon session storage and owner-account verification | implemented |
| PostgreSQL schema, constraints, indexes and Alembic migration | implemented |
| Telethon connection, reconnect support and /status | implemented |
| Three-minute private-chat reminder (optional, disabled by default) | implemented |
| Automatic AI replies | blocked pending Telegram permission and per-chat consent |
| History import and incremental sync | not implemented yet |
| /sync and encrypted /backup commands | not implemented yet |
| AI-generated replies and chat memory | disabled / not implemented |

## Private-chat reminders

- A new incoming **private** message starts (or resets) a 180-second timer only when REPLY_REMINDERS_ENABLED=true.
- If the owner sends any message or edits an outgoing message in that same private chat, the timer is cancelled.
- If no owner reply arrives, one reminder is sent to the owner's Saved Messages with the contact name, optional username, chat ID and last message ID. Reminders are disabled by default.
- The reminder does not include the incoming message text and does not send any Telegram content to an AI provider.
- Only one reminder is sent per conversation until the owner replies. New messages do not cause repeated reminders while that reminder is outstanding.
- Telegram online/offline status is deliberately not used: other desktop applications can keep the account online without the owner actually replying.
- Pending timers are held in process memory; a worker restart clears timers that have not fired yet. The feature starts cleanly again after restart.

## AI provider status

AI-generated responses are not active. Telegram's API and content-licensing terms restrict use or deployment of AI on Telegram-derived content; the terms describe a narrow exception that may be granted when every relevant participant gives explicit, informed, affirmative and continuing consent for the specific chat/context. Consent in one chat does not transfer to another. Do not enable a third-party AI provider until the Telegram permission/terms position and the chat participants' consent have been established.

The user-suggested unofficial proxy endpoint is not configured. Only official provider endpoints should be considered later, after a privacy and terms review. API keys must be stored as private environment variables, never in the repository.

## Local setup

Python 3.12+ and PostgreSQL are required.

1. Create a virtual environment and install: python -m pip install -e ".[dev]"
2. Copy .env.example to .env. On Windows local setup, set DATA_DIR=./data instead of /data.
3. Set TELEGRAM_API_ID, TELEGRAM_API_HASH, OWNER_TELEGRAM_ID and DATABASE_URL.
4. Generate two different encryption keys: python -m abdulloh_assistant.security.keygen
5. Put SESSION_ENCRYPTION_KEY and BACKUP_ENCRYPTION_KEY into .env.
6. Authorize your account once: abdulloh-assistant-auth
7. Start the app: python main.py

The authorization command asks for your phone number, Telegram login code and (if enabled) 2FA password in the local terminal. It verifies OWNER_TELEGRAM_ID and stores only the encrypted Telethon session under DATA_DIR/session. Do not share the session file or paste it into chat.

The app runs Alembic migrations at startup. Commands are sent from your own Telegram account:
- /status reports whether the client is connected, whether automatic replies are disabled, and the reminder setting.
- /sync currently reports that history sync is not implemented.

## Free deployment

The GitHub branch feature/telegram-runtime is prepared for a Python worker host.

FadeHost currently advertises one free app per verified account, 256 MB RAM, 0.25 vCPU and 3 GB persistent /data storage, without a payment card. Its rules explicitly allow a Telegram user session for your own account. The app process stays running; the free tier has a 1 GB/day traffic limit. See https://www.fadehost.com/docs/app-free-plan/ and https://www.fadehost.com/docs/app-hosting/.

Deployment steps:
1. Create a FadeHost account and verify your email.
2. Create an app from https://github.com/abdulloh042006-debug/userbot and select branch feature/telegram-runtime.
3. Set start command to python main.py.
4. Add all required environment variables from .env.example as private host variables.
5. Create one free PostgreSQL database in FadeHost under Databases → New database. FadeHost currently offers one free database per verified account with 512 MB RAM, 0.5 vCPU and 5 GB storage. Keep public access OFF. Use the private hostname and credentials shown in Connect to build DATABASE_URL in this format: postgresql+asyncpg://USER:PASSWORD@PRIVATE_HOST:5432/DATABASE.
6. Upload the encrypted local session file to /data/session/telegram.session.enc using the host file manager. Keep the exact same SESSION_ENCRYPTION_KEY used when it was created.
7. Deploy and inspect the live logs. Confirm Telegram and database outbound access in the host firewall.

Do not expose PostgreSQL publicly. Never commit .env, plaintext StringSession values, encrypted session files, database dumps or encryption keys.

## Tests

Tests use a disposable PostgreSQL database and never contact Telegram. Run:
- ruff check .
- mypy src
- pytest -q
