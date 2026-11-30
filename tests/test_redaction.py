import io
import json
import logging

from cryptography.fernet import Fernet

from abdulloh_assistant.configuration.logging_setup import configure_logging
from abdulloh_assistant.security.redaction import (
    redact,
    register_secret,
    sanitize_details,
    unregister_secret,
)


def test_database_password_redacted():
    out = redact("connecting postgresql+asyncpg://abdulloh:S3cr3t!pw@postgres:5432/db")
    assert "S3cr3t!pw" not in out
    assert "abdulloh" in out and "postgres:5432" in out


def test_common_credentials_redacted():
    fernet = Fernet.generate_key().decode()
    samples = [
        "0123456789abcdef0123456789abcdef",
        "123456789:AAH" + "x" * 32,
        fernet,
        "password=hunter2",
        "verification_code: 12345",
        'token="abc def"',
    ]
    for sample in samples:
        assert "[REDACTED]" in redact(f"x {sample} y"), sample
    assert "hunter2" not in redact("password=hunter2")
    assert "12345" not in redact("verification_code: 12345")
    assert fernet not in redact(f"key {fernet}")


def test_harmless_text_untouched():
    text = "Imported 100 messages from dialog 42 in 1.5s (error_code=5)"
    assert redact(text) == text


def test_registered_secret_is_redacted_everywhere():
    register_secret("my-2fa-passphrase")
    try:
        assert "my-2fa-passphrase" not in redact("user typed my-2fa-passphrase ok")
    finally:
        unregister_secret("my-2fa-passphrase")
    assert redact("my-2fa-passphrase") == "my-2fa-passphrase"


def test_short_values_not_registered():
    register_secret("ab")
    assert redact("ab cd") == "ab cd"


def test_sanitize_details_nested():
    cleaned = sanitize_details(
        {
            "command": "/sync",
            "password": "x",
            "nested": {"api_hash": "y", "ok": 1, "dsn": "z"},
            "items": [{"token": "t"}, "postgresql+asyncpg://u:pw@h/d"],
        }
    )
    dumped = json.dumps(cleaned)
    for leaked in ('"x"', '"y"', '"z"', '"t"', "pw@"):
        assert leaked not in dumped
    assert cleaned["command"] == "/sync"
    assert cleaned["nested"]["ok"] == 1  # type: ignore[index]


def test_json_logs_are_structured_and_redacted():
    stream = io.StringIO()
    configure_logging("INFO", stream)
    logging.getLogger("x").warning(
        "dsn postgresql+asyncpg://u:pw123@h/d", extra={"password": "abc", "dialog_id": 5}
    )
    record = json.loads(stream.getvalue())
    assert record["level"] == "WARNING"
    assert record["dialog_id"] == 5
    assert record["password"] == "[REDACTED]"
    assert "pw123" not in stream.getvalue()
    assert record["ts"].endswith("+00:00")
