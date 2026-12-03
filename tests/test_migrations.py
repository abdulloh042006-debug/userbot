from alembic import command
from sqlalchemy import create_engine, inspect, text

from tests.conftest import _sync, alembic_config

EXPECTED_TABLES = {
    "telegram_accounts",
    "dialogs",
    "contacts",
    "messages",
    "import_jobs",
    "sync_state",
    "admin_commands",
    "audit_logs",
    "system_state",
}


def tables(url: str) -> set[str]:
    eng = create_engine(_sync(url))
    try:
        return set(inspect(eng).get_table_names()) - {"alembic_version"}
    finally:
        eng.dispose()


def test_upgrade_check_downgrade_upgrade(temp_database):
    cfg = alembic_config(temp_database)
    command.upgrade(cfg, "head")
    assert tables(temp_database) == EXPECTED_TABLES
    command.check(cfg)  # models and migration agree: no drift
    command.downgrade(cfg, "base")
    assert tables(temp_database) == set()
    command.upgrade(cfg, "head")
    assert tables(temp_database) == EXPECTED_TABLES


def test_seed_state_and_idempotent_upgrade(temp_database):
    cfg = alembic_config(temp_database)
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # second run is a no-op
    eng = create_engine(_sync(temp_database))
    with eng.connect() as conn:
        rows = dict(conn.execute(text("SELECT key, value FROM system_state")).all())
    eng.dispose()
    assert rows == {"paused": False, "sync_paused": False, "phase": 1}


def test_every_table_has_timestamps(temp_database):
    command.upgrade(alembic_config(temp_database), "head")
    eng = create_engine(_sync(temp_database))
    insp = inspect(eng)
    for table in EXPECTED_TABLES - {"audit_logs"}:
        names = {c["name"] for c in insp.get_columns(table)}
        assert {"created_at", "updated_at"} <= names, table
    assert "created_at" in {c["name"] for c in insp.get_columns("audit_logs")}
    eng.dispose()
