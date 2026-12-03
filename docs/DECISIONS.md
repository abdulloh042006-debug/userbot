# Architectural decisions

1. **Async stack end to end** (asyncio, Telethon, SQLAlchemy 2.x async + asyncpg). One event loop, no thread bridging.
2. **Domain values as `VARCHAR` + CHECK, not PostgreSQL enums.** Adding a value is a one-line migration; enums need `ALTER TYPE`.
3. **Foreign keys RESTRICT for data-bearing rows.** Archived messages cannot disappear through a stray delete. Only derived data (`sync_state`) cascades.
4. **Per-dialog sync cursors with backward backfill.** `oldest_message_id` is the resume point; `newest_message_id` drives incremental sync. A crash loses at most one page, and writes are idempotent via `UNIQUE(dialog_id, telegram_message_id)` + `ON CONFLICT DO NOTHING`.
5. **One active import job per account**, enforced by a partial unique index, not application logic.
6. **Secret Chats excluded structurally**, not just skipped in code: the schema cannot represent them.
7. **Audit log is append-only in the database** (trigger). TRUNCATE is intentionally allowed so a development database can be reset.
8. **Session encryption with Fernet; backups with streaming AES-256-GCM.** Backups can be large, so they are framed in chunks with counter and final-flag bound into the AAD (detects truncation, reordering, bit flips). The backup key must be high entropy; HKDF does not stretch weak passwords.
9. **Redaction at the formatter**, not at call sites, so a forgotten `extra=` or exception message cannot leak. Exact-match registration covers runtime secrets (session string, 2FA password).
10. **Validation errors hide inputs** (`hide_input_in_errors`) so a malformed secret is never echoed at startup.
11. **Phase 1 invariant in configuration:** `AUTO_REPLY_ENABLED=true` fails validation.
