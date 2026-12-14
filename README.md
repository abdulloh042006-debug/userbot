# Abdulloh Assistant

Personal Telegram assistant connected to the owner's own Telegram profile through the official Telegram Business / Secretary Mode Bot API, with the existing encrypted Telethon session retained for detecting owner replies.

## Contextual replies and privacy
- The connected Telegram Business bot handles only fresh, private text messages from
  people in a chat linked to this owner. Replies are disclosed as AI, after a
  three-minute pause. A human owner reply, edits, deletions, disabling or withdrawing
  consent cancel pending generation. There is no fixed fallback reply.
- First tell each contact what the assistant does. The contact requests `/ai info`
  and explicitly sends `/ai agree` within one hour in that same chat. Consent expires
  after 30 days. `/ai stop` revokes and clears the chat's context immediately.
  Do not share the control account or import prior Telegram messages.
- Once enabled, the assistant keeps up to 12 recent non-sensitive messages or replies and short, locally selected older excerpts
  per chat, encrypted at rest in `DATA_DIR/private_reply/state.sqlite3`; retention is
  seven days and expired state is pruned hourly while running. Opt-outs and Telegram
  deletions purge stored context. Telegram IDs/timestamps used for deduplication also
  expire after seven days. The directory must be persistent and private; do not copy
  it into externally shared backups.
- Short acknowledgements and emoji-only replies are ignored. A local filter keeps common
  sensitive messages out of AI requests, and the model can independently choose to skip or
  request manual review. Reviews alert the owner without copying the text. The owner opens
  the chat and answers directly. Start the management bot's private chat first to receive
  these alerts.
- Limits: one delivery attempt per chat every ten minutes; at most two in a row in a
  sliding 24-hour guard unless the owner replies; no repost of identical output for a day.
  A provider error produces no message. Ambiguous send failures are never retried.
- The legacy free GET endpoint and free Gemini credentials are not used. Configure only an
  Ollama server you control: `PRIVATE_AI_URL`, `PRIVATE_AI_MODEL`, `PRIVATE_AI_CONFIRMED=true`
  and, for remote HTTPS, `PRIVATE_AI_TOKEN` for the authenticating gateway. For local tests use
  `http://127.0.0.1:11434`. Don't expose unauthenticated Ollama publicly. The 256 MB FadeHost
  worker is intended to call a separate machine, not host model weights itself. Don't enable
  the provider before verifying access, retention and consent wording. No billable API is
  selected or configured here.
- Use `/auto on`, `/auto off`, and `/auto status` in Saved Messages or the private
  management bot. New setups default to off. Existing owner-controlled state is retained,
  but no AI request or automatic reply occurs until a private provider and chat consent exist.
  To revoke all recipients independently, disconnect or unshare the bot in Telegram.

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

### Older context

After explicit consent, the assistant may add up to three relevant, short verbatim excerpts
from older human messages to the 12 most recent messages in the same chat. It chooses by
topic words locally, never fetches old Telegram history, and does not save automated replies
or identifiable sensitive details as older excerpts. Older excerpts are encrypted, limited to
24 per chat and expire seven days after the original turn. Deleting the original Telegram
message deletes its excerpt. Opting out with /ai stop or revoking Business access removes that
memory. Existing users must agree to the updated notice; earlier consent and content are not reused.


### Owner readiness check

/auto status reports the automatic-reply switch separately from a configured endpoint and a
recently successful synthetic health check. /auto check is owner-only, accepts a fresh
command, and probes the configured model with a fixed synthetic payload. It does not send
Telegram messages or chat history to the AI endpoint and does not enable auto-reply, request
consent, or prove end-to-end delivery in a real chat. Successful verification expires after
15 minutes or on restart; a failed new test immediately clears it. Private chat opt-in and
opt-out acknowledge a successful state change once, when delivery is still allowed. Opt-out
always cancels replies and removes local memory even if its confirmation cannot be sent.

### Trace a Telegram request without reading message contents

At the default INFO log level, `Userbot request` events carry a UTC timestamp,
a random per-request reference, route (`business` or owner `control`), and stage.
Filter by the reference to distinguish `received` from `reply_sent` or a block
such as `ai_not_configured`, `consent_missing`, `cancelled`, or `handler_failed`.
`reply_sent` confirms Telegram returned a message ID, not that a person read it.
The trace contains no Telegram IDs, text, names, usernames, or credentials. It is
bounded separately for business and owner traffic. A missing trace by itself is
not proof that Telegram never delivered a request (e.g. rate limit, log retention,
ineligible update, or another worker). Do not collect private payloads to debug it.
