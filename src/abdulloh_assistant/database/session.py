"""Async engine / session helpers and a database health probe."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(url: str, *, echo: bool = False, **kwargs: Any) -> AsyncEngine:
    kwargs.setdefault("pool_pre_ping", True)
    kwargs.setdefault("connect_args", {"timeout": 10, "server_settings": {"timezone": "UTC"}})
    return create_async_engine(url, echo=echo, **kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """Commit on success, roll back on any error (including cancellation)."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


@dataclass(frozen=True)
class DatabaseHealth:
    ok: bool
    latency_ms: float | None = None
    error: str | None = None  # exception class name only: messages may contain the DSN


async def check_database(engine: AsyncEngine, timeout_seconds: float = 5.0) -> DatabaseHealth:
    started = perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds), engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        return DatabaseHealth(ok=False, error=type(exc).__name__)
    return DatabaseHealth(ok=True, latency_ms=(perf_counter() - started) * 1000)
