"""Shared fixtures. DB tests need a reachable PostgreSQL server (TEST_DATABASE_URL); they
create and drop a throwaway database and never touch real data. No Telegram access."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from abdulloh_assistant.database.session import create_engine, create_session_factory

ROOT = Path(__file__).resolve().parents[1]
ADMIN_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/postgres"
)


def _sync(url: str) -> str:
    return url.replace("+asyncpg", "+psycopg")


def _replace_db(url: str, name: str) -> str:
    return url.rsplit("/", 1)[0] + "/" + name


def alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def pg_admin() -> Iterator[str]:
    engine = create_sync_engine(_sync(ADMIN_URL), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        engine.dispose()
        pytest.skip("PostgreSQL test server not reachable (set TEST_DATABASE_URL)")
    yield ADMIN_URL
    engine.dispose()


@pytest.fixture
def temp_database(pg_admin: str) -> Iterator[str]:
    """A fresh, empty database (no schema). Yields its asyncpg URL."""
    name = f"abd_test_{uuid.uuid4().hex[:10]}"
    admin = create_sync_engine(_sync(pg_admin), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield _replace_db(pg_admin, name)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="session")
def migrated_url(pg_admin: str) -> Iterator[str]:
    """One database migrated to head via Alembic, shared by the DB tests."""
    name = f"abd_test_{uuid.uuid4().hex[:10]}"
    admin = create_sync_engine(_sync(pg_admin), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = _replace_db(pg_admin, name)
    command.upgrade(alembic_config(url), "head")
    yield url
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_engine(migrated_url, poolclass=NullPool)
    yield eng
    async with eng.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                "AND tablename <> 'alembic_version'"
            )
        )
        tables = ", ".join(f'"{r[0]}"' for r in rows)
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await eng.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)


@pytest.fixture
def valid_env() -> dict[str, str]:
    return {
        "TELEGRAM_API_ID": "12345",
        "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
        "OWNER_TELEGRAM_ID": "777000111",
        "DATABASE_URL": "postgresql+asyncpg://user:dbpass@localhost:5432/db",
        "SESSION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "BACKUP_ENCRYPTION_KEY": "b" * 48,
    }
