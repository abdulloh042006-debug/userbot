"""Domain value sets. Stored as short strings guarded by CHECK constraints (not native
PostgreSQL enums) so adding a value is a trivial migration."""

from __future__ import annotations

from enum import StrEnum


class DialogType(StrEnum):
    # Secret chats are intentionally absent: they are never imported (CHECK-enforced).
    PRIVATE = "private"
    BOT = "bot"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


class ImportJobKind(StrEnum):
    INITIAL = "initial"
    INCREMENTAL = "incremental"


class ImportJobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_IMPORT_STATUSES = (
    ImportJobStatus.PENDING,
    ImportJobStatus.RUNNING,
    ImportJobStatus.PAUSED,
)


class SyncStatus(StrEnum):
    IDLE = "idle"
    SYNCING = "syncing"
    PAUSED = "paused"
    ERROR = "error"


class CommandStatus(StrEnum):
    RECEIVED = "received"
    REJECTED = "rejected"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ActorType(StrEnum):
    OWNER = "owner"
    SYSTEM = "system"
    UNAUTHORIZED = "unauthorized"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


def sql_in(column: str, enum: type[StrEnum]) -> str:
    """``column IN ('a', 'b', ...)`` for CHECK constraints."""
    values = ", ".join(f"'{member.value}'" for member in enum)
    return f"{column} IN ({values})"
