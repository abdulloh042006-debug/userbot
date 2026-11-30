# Abdulloh Assistant

Personal Telegram AI secretary (userbot on the owner's account, via Telethon/MTProto).

**Phase 1 goal:** Telegram foundation, history storage and sync, security, admin tooling.
**Automatic replies are disabled and the app refuses to start if `AUTO_REPLY_ENABLED=true`.**

## Status

Phase 1 is being built in steps. This repository currently contains step 1 (core):

| Area | State |
|---|---|
| Configuration (Pydantic Settings, validation, timezone helpers, redacting JSON logging) | done |
| Security (Fernet session encryption, encrypted session store, 0700/0600 filesystem rules, owner authorizer, streaming AES-256-GCM backup encryption, secret redaction) | done |
| Database (9 tables, constraints, indexes, Alembic migration, append-only audit log) | done |
| Telegram adapter, auth, reconnection, history import, incremental sync | **not started** |
| Admin commands (`/status`, `/sync`, ...), `/backup` (pg_dump + encryption) | **not started** |
| Dockerfile, docker-compose, deployment docs | **not started** |

See `docs/DECISIONS.md` for architectural decisions.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

# Generate encryption keys (copy into .env)
python -m abdulloh_assistant.security.keygen
cp .env.example .env   # then fill in; never commit .env

# Tests need a PostgreSQL server; they create and drop throwaway databases.
export TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/postgres
pytest
ruff check . && mypy src
```

### Migrations

```bash
export DATABASE_URL=postgresql+asyncpg://user:pass@127.0.0.1:5432/abdulloh
alembic upgrade head
alembic downgrade base      # development only
```

## Security rules

* Secrets only via environment / `.env` (git-ignored). Nothing is hardcoded.
* The Telegram session is stored only encrypted (Fernet) at `DATA_DIR/session/`, mode 0600 in a 0700 directory.
* Logs are JSON and pass through a redactor (DSN passwords, API hash, keys, long tokens, registered secrets).
* Admin access is decided by numeric Telegram ID on every command; denials are generic.
* `audit_logs` rejects UPDATE/DELETE at the database level.
* Secret Chats cannot be stored: `dialogs.dialog_type` has no `secret` value (CHECK constraint).
