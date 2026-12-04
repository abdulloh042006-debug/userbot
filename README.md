# Abdulloh Assistant

Personal Telegram assistant connected to the owner's own Telegram profile through the official Telegram Business / Secretary Mode Bot API, with the existing encrypted Telethon session retained for detecting owner replies.

## Current behavior

- Telegram's connected business bot receives permitted private-chat messages through business_message updates.
- A new incoming text message starts a 180-second quiet-period timer. Each further incoming message in that chat resets the timer.
- If the owner sends a message in that chat before the timer fires, Telethon detects the outgoing message and cancels the pending reply.
- After three quiet minutes, the bot sends a short Uzbek acknowledgement on behalf of the owner's profile using business_connection_id.
- Only private chats with a live Business connection and the can_reply right are handled. Groups, bot senders and non-text messages are ignored.
- The bot does not mark messages as read or delete messages. Those permissions are not needed.
- Automatic replies default to ON. /auto on, /auto off and /auto status can be sent in Saved Messages or to @userrob_bot. The switch is persisted in PostgreSQL and survives restarts.
- Saved Messages reminders remain OFF by default.

## AI provider status

The first-pass reply composer uses local Uzbek templates; it does not send conversation text to an external AI provider. This is an automatic acknowledgement, not an AI-generated contextual answer. A real LLM provider still needs to be selected and configured. Do not forward private Telegram message content to a third-party AI service until the relevant Telegram terms, privacy disclosure and each chat participant's explicit consent requirements have been addressed.

## Configuration

Required Telegram secrets and IDs are private hosting environment variables. In addition to the existing Telethon session, configure:

- BOT_TOKEN: token for the bot with Secretary Mode enabled in @BotFather.
- AUTO_REPLY_ENABLED=true: initial default; runtime changes are stored in system_state.
- REPLY_REMINDER_DELAY_SECONDS=180: three-minute quiet window.
- REPLY_REMINDERS_ENABLED=false: keep Saved Messages reminders disabled.

Never put BOT_TOKEN, Telegram API credentials, session encryption keys, database URLs or encrypted session files in Git.

## Owner controls

Send these commands from the owner's Telegram account, either in Saved Messages through Telethon or to @userrob_bot after starting its control chat:

- /auto on — enable replies.
- /auto off — disable replies and cancel pending timers.
- /auto status — show current state and the delay.
- /status — show service state.

The Telegram account owner can also disconnect the Secretary Mode bot under **My Profile → Edit Info → Chat Automation**.

## Local setup

Python 3.12+ and PostgreSQL are required.

1. Create a virtual environment and install: python -m pip install -e ".[dev]".
2. Copy .env.example to .env. On Windows local setup, set DATA_DIR=./data instead of /data.
3. Set TELEGRAM_API_ID, TELEGRAM_API_HASH, OWNER_TELEGRAM_ID, DATABASE_URL and BOT_TOKEN.
4. Generate two different encryption keys: python -m abdulloh_assistant.security.keygen.
5. Put SESSION_ENCRYPTION_KEY and BACKUP_ENCRYPTION_KEY into .env.
6. Authorize the personal Telegram account once with abdulloh-assistant-auth.
7. Enable Secretary Mode with @BotFather and connect the bot in Telegram profile Chat Automation. Grant Read Messages and Reply to Messages only.
8. Start the app: python main.py.

The authorization command asks for the phone number, Telegram login code and (if enabled) 2FA password in the local terminal. It verifies OWNER_TELEGRAM_ID and stores only the encrypted Telethon session under DATA_DIR/session. Do not share the session file or paste it into chat.

## Deployment on FadeHost

The worker is deployed from the userbot repository, branch feature/telegram-runtime after changes are merged into that branch.

- Start command: python main.py
- Build command: pip install -e .
- Keep PostgreSQL private. Use the private database hostname and credentials in DATABASE_URL.
- Keep the encrypted Telethon session at /data/session/telegram.session.enc using the same SESSION_ENCRYPTION_KEY that encrypted it.
- Store BOT_TOKEN only in the hosting Environment Variables panel.

## Tests

Run:

- ruff check .
- mypy src
- pytest -q
