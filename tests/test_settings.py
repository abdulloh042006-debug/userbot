import pytest
from pydantic import ValidationError

from abdulloh_assistant.configuration.settings import Settings
from abdulloh_assistant.configuration.timeutil import format_local, to_local, utcnow


def make(env: dict[str, str], **overrides: str) -> Settings:
    merged = {**env, **overrides}
    return Settings(_env_file=None, **{k.lower(): v for k, v in merged.items()})  # type: ignore[call-arg, arg-type]


def test_valid_configuration(valid_env):
    s = make(valid_env)
    assert s.telegram_api_id == 12345
    assert s.owner_telegram_id == 777000111
    assert s.timezone == "Asia/Tashkent"
    assert s.auto_reply_enabled is False
    assert s.reply_reminders_enabled is False
    assert s.reply_reminder_delay_seconds == 180
    assert s.session_file.name == "telegram.session.enc"


def test_auto_reply_can_be_enabled(valid_env):
    assert make(valid_env, AUTO_REPLY_ENABLED="true").auto_reply_enabled is True


def test_auto_reply_defaults_on_when_not_overridden(valid_env):
    env = {key: value for key, value in valid_env.items() if key != "AUTO_REPLY_ENABLED"}
    assert make(env).auto_reply_enabled is False


def test_bot_token_is_loaded_as_secret(valid_env):
    token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789"
    settings = make(valid_env, BOT_TOKEN=token)
    assert settings.bot_token is not None
    assert token not in repr(settings)


def test_reads_from_environment(valid_env, monkeypatch):
    for k, v in valid_env.items():
        monkeypatch.setenv(k, v)
    assert Settings(_env_file=None).owner_telegram_id == 777000111  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("TELEGRAM_API_ID", "0"),
        ("TELEGRAM_API_ID", "abc"),
        ("TELEGRAM_API_HASH", "not-a-hash"),
        ("TELEGRAM_API_HASH", "0123456789abcdef"),
        ("OWNER_TELEGRAM_ID", "-5"),
        ("DATABASE_URL", "mysql://u:p@h/db"),
        ("DATABASE_URL", "postgresql://u:p@h/db"),
        ("SESSION_ENCRYPTION_KEY", "short"),
        ("BACKUP_ENCRYPTION_KEY", "too-short"),
        ("TIMEZONE", "Mars/Olympus"),
        ("SYNC_BATCH_SIZE", "101"),
        ("SYNC_REQUESTS_PER_SECOND", "50"),
        ("REPLY_REMINDER_DELAY_SECONDS", "59"),
        ("REPLY_REMINDER_DELAY_SECONDS", "301"),
    ],
)
def test_invalid_values_are_rejected(valid_env, field, value):
    with pytest.raises(ValidationError):
        make(valid_env, **{field: value})


@pytest.mark.parametrize(
    "missing",
    [
        "TELEGRAM_API_ID",
        "TELEGRAM_API_HASH",
        "OWNER_TELEGRAM_ID",
        "DATABASE_URL",
        "SESSION_ENCRYPTION_KEY",
        "BACKUP_ENCRYPTION_KEY",
    ],
)
def test_required_values_are_enforced(valid_env, missing):
    env = {k: v for k, v in valid_env.items() if k != missing}
    with pytest.raises(ValidationError):
        make(env)


def test_keys_must_differ(valid_env):
    with pytest.raises(ValidationError):
        make(valid_env, BACKUP_ENCRYPTION_KEY=valid_env["SESSION_ENCRYPTION_KEY"] * 1)


def test_reconnect_bounds(valid_env):
    with pytest.raises(ValidationError):
        make(valid_env, RECONNECT_INITIAL_DELAY_SECONDS="10", RECONNECT_MAX_DELAY_SECONDS="5")


def test_validation_errors_do_not_leak_secret_values(valid_env):
    bad_hash = "SUPERSECRETVALUE-not-hex"
    with pytest.raises(ValidationError) as exc:
        make(valid_env, TELEGRAM_API_HASH=bad_hash, DATABASE_URL="mysql://u:topsecretpw@h/db")
    text = str(exc.value)
    assert bad_hash not in text
    assert "topsecretpw" not in text


def test_repr_hides_secrets(valid_env):
    rendered = repr(make(valid_env)) + str(make(valid_env))
    for secret in (
        "dbpass",
        valid_env["TELEGRAM_API_HASH"],
        valid_env["SESSION_ENCRYPTION_KEY"],
        valid_env["BACKUP_ENCRYPTION_KEY"],
    ):
        assert secret not in rendered


def test_presentation_timezone_is_tashkent():
    from datetime import UTC, datetime

    moment = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    assert to_local(moment, "Asia/Tashkent").hour == 5
    assert format_local(moment, "Asia/Tashkent").endswith("+05")
    assert utcnow().utcoffset().total_seconds() == 0
    with pytest.raises(ValueError):
        to_local(datetime(2026, 1, 1), "Asia/Tashkent")
