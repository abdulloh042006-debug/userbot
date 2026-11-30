"""PostgreSQL schema (SQLAlchemy 2.x).

Conventions
-----------
* All timestamps are ``timestamptz`` and hold UTC; presentation converts to the
  configured zone (Asia/Tashkent by default).
* Telegram identifiers are ``BIGINT``. ``dialogs.telegram_peer_id`` is the Telethon
  *marked* peer id (negative for chats/channels, e.g. ``-100...``).
* Data-bearing foreign keys use RESTRICT so a stray delete can never silently destroy
  archived history; derived rows (``sync_state``) cascade.
* Message text must be stripped of NUL (``\\x00``) bytes by the normaliser: PostgreSQL
  rejects them in ``text`` columns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from abdulloh_assistant.database.base import Base, TimestampMixin
from abdulloh_assistant.database.enums import (
    ACTIVE_IMPORT_STATUSES,
    ActorType,
    CommandStatus,
    DialogType,
    ImportJobKind,
    ImportJobStatus,
    Severity,
    SyncStatus,
    sql_in,
)

_EMPTY_JSON = text("'{}'::jsonb")


class TelegramAccount(TimestampMixin, Base):
    __tablename__ = "telegram_accounts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(255))
    last_name: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Contact(TimestampMixin, Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("account_id", "telegram_user_id", name="uq_contacts_account_user"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("telegram_accounts.id", ondelete="RESTRICT"), index=True
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger)
    first_name: Mapped[str | None] = mapped_column(String(255))
    last_name: Mapped[str | None] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(64))
    phone: Mapped[str | None] = mapped_column(String(32))  # PII; only if Telegram provides it
    is_bot: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_self: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_deleted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class Dialog(TimestampMixin, Base):
    __tablename__ = "dialogs"
    __table_args__ = (
        UniqueConstraint("account_id", "telegram_peer_id", name="uq_dialogs_account_peer"),
        CheckConstraint(sql_in("dialog_type", DialogType), name="dialog_type"),
        Index("ix_dialogs_account_last_message_at", "account_id", "last_message_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("telegram_accounts.id", ondelete="RESTRICT"))
    telegram_peer_id: Mapped[int] = mapped_column(BigInteger)
    dialog_type: Mapped[str] = mapped_column(String(20))
    title: Mapped[str | None] = mapped_column(String(512))
    username: Mapped[str | None] = mapped_column(String(64))
    contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    sync_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    unread_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(TimestampMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        # Duplicate prevention: also the conflict target for idempotent upserts.
        UniqueConstraint(
            "dialog_id", "telegram_message_id", name="uq_messages_dialog_telegram_message"
        ),
        Index("ix_messages_dialog_sent_at", "dialog_id", "sent_at"),
        Index("ix_messages_sender_id", "sender_id"),
        Index("ix_messages_sent_at", "sent_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dialog_id: Mapped[int] = mapped_column(ForeignKey("dialogs.id", ondelete="RESTRICT"))
    telegram_message_id: Mapped[int] = mapped_column(BigInteger)
    sender_id: Mapped[int | None] = mapped_column(BigInteger)
    sender_contact_id: Mapped[int | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL")
    )
    sender_name: Mapped[str | None] = mapped_column(String(255))
    is_outgoing: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_service: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    text: Mapped[str | None] = mapped_column(Text)
    text_hash: Mapped[str | None] = mapped_column(String(64))  # sha256 hex; detects edits
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)
    grouped_id: Mapped[int | None] = mapped_column(BigInteger)  # album id
    media_type: Mapped[str | None] = mapped_column(String(50))
    media_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # metadata only
    forward_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ImportJob(TimestampMixin, Base):
    """Account-wide import run. At most one active job per account (partial unique index);
    per-dialog progress and error isolation live in ``sync_state``."""

    __tablename__ = "import_jobs"
    __table_args__ = (
        CheckConstraint(sql_in("kind", ImportJobKind), name="kind"),
        CheckConstraint(sql_in("status", ImportJobStatus), name="status"),
        Index(
            "uq_import_jobs_one_active_per_account",
            "account_id",
            unique=True,
            postgresql_where=text(
                "status IN (" + ", ".join(f"'{s.value}'" for s in ACTIVE_IMPORT_STATUSES) + ")"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("telegram_accounts.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), server_default=ImportJobStatus.PENDING.value)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dialogs_total: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    dialogs_completed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    dialogs_failed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    messages_imported: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    flood_wait_seconds_total: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)  # sanitised before storing


class SyncState(TimestampMixin, Base):
    """Per-dialog cursors.

    Backfill walks *backwards* from the newest message: ``oldest_message_id`` is the
    ``offset_id`` for the next page, and ``backfill_complete`` flips when a page comes back
    empty. Incremental sync then asks only for ids above ``newest_message_id``.
    """

    __tablename__ = "sync_state"
    __table_args__ = (
        CheckConstraint(sql_in("status", SyncStatus), name="status"),
        Index("ix_sync_state_status", "status"),
        Index("ix_sync_state_next_retry_at", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dialog_id: Mapped[int] = mapped_column(
        ForeignKey("dialogs.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(20), server_default=SyncStatus.IDLE.value)
    newest_message_id: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    oldest_message_id: Mapped[int | None] = mapped_column(BigInteger)
    backfill_complete: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    messages_synced: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_import_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_jobs.id", ondelete="SET NULL")
    )


class AdminCommand(TimestampMixin, Base):
    """Every command received from anyone, including rejected ones."""

    __tablename__ = "admin_commands"
    __table_args__ = (
        CheckConstraint(sql_in("status", CommandStatus), name="status"),
        Index("ix_admin_commands_created_at", "created_at"),
        Index("ix_admin_commands_sender_created", "sender_telegram_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("telegram_accounts.id", ondelete="SET NULL")
    )
    sender_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    command: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[str | None] = mapped_column(String(500))  # redacted + truncated
    status: Mapped[str] = mapped_column(String(20), server_default=CommandStatus.RECEIVED.value)
    error_code: Mapped[str | None] = mapped_column(String(100))
    duration_ms: Mapped[int | None] = mapped_column(Integer)


class AuditLog(Base):
    """Append-only (enforced by a database trigger in the initial migration)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint(sql_in("actor_type", ActorType), name="actor_type"),
        CheckConstraint(sql_in("severity", Severity), name="severity"),
        Index("ix_audit_logs_created_at", "created_at"),
        Index("ix_audit_logs_event_created", "event_type", "created_at"),
        Index("ix_audit_logs_actor_created", "actor_telegram_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor_type: Mapped[str] = mapped_column(String(20))
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(String(100))
    severity: Mapped[str] = mapped_column(String(20), server_default=Severity.INFO.value)
    entity_type: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=_EMPTY_JSON)


class SystemState(TimestampMixin, Base):
    """Small key/value store for runtime flags (e.g. ``sync_paused``, ``paused``)."""

    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
