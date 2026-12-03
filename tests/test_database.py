import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError

from abdulloh_assistant.database.models import (
    AdminCommand,
    AuditLog,
    Dialog,
    ImportJob,
    Message,
    SyncState,
    SystemState,
)
from abdulloh_assistant.database.session import check_database, create_engine, session_scope
from tests.factories import make_account, make_dialog, make_message


async def test_duplicate_message_rejected_by_constraint(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        dialog = await make_dialog(s, account)
        s.add(make_message(dialog, 1))
        await s.commit()
        s.add(make_message(dialog, 1))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_idempotent_upsert_never_duplicates(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        dialog = await make_dialog(s, account)
        values = [
            {
                "dialog_id": dialog.id,
                "telegram_message_id": i,
                "sent_at": datetime(2026, 1, 1, tzinfo=UTC),
                "text": "x",
            }
            for i in (1, 2, 3)
        ]
        stmt = pg_insert(Message).on_conflict_do_nothing(
            index_elements=["dialog_id", "telegram_message_id"]
        )
        await s.execute(stmt, values)
        await s.execute(stmt, values + [{**values[0], "telegram_message_id": 4}])  # replay + 1 new
        await s.commit()
        assert await s.scalar(select(func.count()).select_from(Message)) == 4


async def test_same_message_id_allowed_in_different_dialogs(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        d1, d2 = await make_dialog(s, account, 1), await make_dialog(s, account, 2)
        s.add_all([make_message(d1, 7), make_message(d2, 7)])
        await s.commit()


async def test_secret_chats_cannot_be_stored(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        s.add(Dialog(account_id=account.id, telegram_peer_id=5, dialog_type="secret"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_dialog_unique_per_account_peer(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        await make_dialog(s, account, 9)
        s.add(Dialog(account_id=account.id, telegram_peer_id=9, dialog_type="group"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_timestamps_are_utc_and_updated_at_moves(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        await s.commit()
        created, first_updated = account.created_at, account.updated_at
        assert created.utcoffset().total_seconds() == 0
        await s.execute(
            update(type(account)).where(type(account).id == account.id).values(username="new")
        )
        await s.commit()
        await s.refresh(account)
        assert account.updated_at > first_updated
        assert account.created_at == created


async def test_restrict_protects_history_but_sync_state_cascades(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        with_history = await make_dialog(s, account, 1)
        s.add(make_message(with_history, 1))
        empty = await make_dialog(s, account, 2)
        s.add_all([SyncState(dialog_id=empty.id), SyncState(dialog_id=with_history.id)])
        await s.commit()
        empty_id, history_id = empty.id, with_history.id

        await s.execute(text("DELETE FROM dialogs WHERE id = :i"), {"i": empty_id})
        assert await s.scalar(select(func.count()).select_from(SyncState)) == 1  # cascaded
        await s.commit()

        with pytest.raises(IntegrityError):
            await s.execute(text("DELETE FROM dialogs WHERE id = :i"), {"i": history_id})
        await s.rollback()


async def test_sync_state_defaults_and_uniqueness(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        dialog = await make_dialog(s, account)
        state = SyncState(dialog_id=dialog.id)
        s.add(state)
        await s.commit()
        assert (state.status, state.newest_message_id, state.backfill_complete) == (
            "idle",
            0,
            False,
        )
        s.add(SyncState(dialog_id=dialog.id))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_only_one_active_import_job_per_account(session_factory):
    async with session_factory() as s:
        account = await make_account(s)
        s.add_all(
            [
                ImportJob(account_id=account.id, kind="initial", status="completed"),
                ImportJob(account_id=account.id, kind="initial", status="failed"),
                ImportJob(account_id=account.id, kind="initial", status="running"),
            ]
        )
        await s.commit()  # finished jobs do not count
        s.add(ImportJob(account_id=account.id, kind="incremental", status="pending"))
        with pytest.raises(IntegrityError):
            await s.commit()


@pytest.mark.parametrize("bad", [{"kind": "weird"}, {"status": "weird"}])
async def test_import_job_check_constraints(session_factory, bad):
    async with session_factory() as s:
        account = await make_account(s)
        s.add(ImportJob(account_id=account.id, **{"kind": "initial", "status": "pending", **bad}))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_audit_log_is_append_only(session_factory):
    async with session_factory() as s:
        s.add(
            AuditLog(actor_type="owner", actor_telegram_id=1, event_type="test", details={"a": 1})
        )
        await s.commit()
        row = (await s.execute(select(AuditLog))).scalar_one()
        assert row.details == {"a": 1}
        assert row.severity == "info"
    async with session_factory() as s:
        with pytest.raises(DBAPIError, match="append-only"):
            await s.execute(text("UPDATE audit_logs SET event_type = 'x'"))
        await s.rollback()
    async with session_factory() as s:
        with pytest.raises(DBAPIError, match="append-only"):
            await s.execute(text("DELETE FROM audit_logs"))
        await s.rollback()


async def test_audit_and_command_validation(session_factory):
    async with session_factory() as s:
        s.add(AuditLog(actor_type="hacker", event_type="x"))
        with pytest.raises(IntegrityError):
            await s.commit()
    async with session_factory() as s:
        s.add(AdminCommand(sender_telegram_id=9, command="/status", status="rejected"))
        await s.commit()
        s.add(AdminCommand(sender_telegram_id=9, command="/status", status="nonsense"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_system_state_json_values(session_factory):
    async with session_factory() as s:
        s.add(SystemState(key="sync_paused", value=True))
        s.add(SystemState(key="cfg", value={"n": [1, 2]}))
        await s.commit()
        assert (await s.get(SystemState, "sync_paused")).value is True
        assert (await s.get(SystemState, "cfg")).value == {"n": [1, 2]}


async def test_session_scope_rolls_back_on_error(session_factory):
    with pytest.raises(RuntimeError):
        async with session_scope(session_factory) as s:
            await make_account(s)
            raise RuntimeError("boom")
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Message)) == 0
        assert await s.scalar(text("SELECT count(*) FROM telegram_accounts")) == 0


async def test_database_health_ok(engine):
    health = await check_database(engine)
    assert health.ok and health.latency_ms is not None and health.error is None


async def test_database_connection_failure_is_reported_without_secrets():
    engine = create_engine("postgresql+asyncpg://user:topsecretpw@127.0.0.1:1/db")
    health = await check_database(engine, timeout_seconds=3)
    await engine.dispose()
    assert not health.ok
    assert health.error and "topsecretpw" not in health.error


async def test_database_timeout_is_reported():
    class _Hang:
        async def __aenter__(self):
            await asyncio.sleep(5)

        async def __aexit__(self, *exc):
            return False

    class _HangingEngine:
        def connect(self):
            return _Hang()

    health = await check_database(_HangingEngine(), timeout_seconds=0.2)  # type: ignore[arg-type]
    assert not health.ok and health.error == "TimeoutError"
