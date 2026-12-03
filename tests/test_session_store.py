import logging
import os
import stat

import pytest
from cryptography.fernet import Fernet

from abdulloh_assistant.configuration.logging_setup import configure_logging
from abdulloh_assistant.security.crypto import DecryptionError, SecretBox
from abdulloh_assistant.security.session_store import EncryptedSessionStore

SESSION = "1" + "AbCdEfGh0123456789_-" * 18  # long, StringSession-like


@pytest.fixture
def store(tmp_path):
    return EncryptedSessionStore(
        tmp_path / "session" / "telegram.session.enc", SecretBox(Fernet.generate_key())
    )


def test_roundtrip_survives_restart(tmp_path):
    key = Fernet.generate_key()
    path = tmp_path / "session" / "s.enc"
    EncryptedSessionStore(path, SecretBox(key)).save(SESSION)
    # "restart": a brand-new store object, same key and path
    assert EncryptedSessionStore(path, SecretBox(key)).load() == SESSION


def test_missing_returns_none(store):
    assert store.load() is None
    assert not store.exists()


def test_session_is_encrypted_on_disk(store):
    store.save(SESSION)
    raw = store._path.read_bytes()
    assert SESSION.encode() not in raw
    assert SESSION[:30].encode() not in raw


def test_permissions_are_restricted(store):
    store.save(SESSION)
    assert stat.S_IMODE(store._path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store._path.parent.stat().st_mode) == 0o700


def test_loose_permissions_are_tightened(store):
    store.save(SESSION)
    os.chmod(store._path, 0o644)
    assert store.load() == SESSION
    assert stat.S_IMODE(store._path.stat().st_mode) == 0o600


def test_wrong_key_or_corruption_raises(store, tmp_path):
    store.save(SESSION)
    other = EncryptedSessionStore(store._path, SecretBox(Fernet.generate_key()))
    with pytest.raises(DecryptionError):
        other.load()
    store._path.write_bytes(b"garbage")
    with pytest.raises(DecryptionError):
        store.load()


def test_empty_session_refused(store):
    with pytest.raises(ValueError):
        store.save("")


def test_delete(store):
    store.save(SESSION)
    store.delete()
    assert not store.exists()
    store.delete()  # idempotent


def test_session_never_reaches_logs(store, caplog):
    import io

    store.save(SESSION)
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    logging.getLogger("t").info("connected with %s", SESSION)
    logging.getLogger("t").info(
        "event", extra={"session_string": SESSION, "note": f"x {SESSION} y"}
    )
    try:
        raise RuntimeError(f"boom {SESSION}")
    except RuntimeError:
        logging.getLogger("t").exception("failed")
    out = stream.getvalue()
    assert SESSION not in out
    assert SESSION[:40] not in out
    assert "[REDACTED]" in out
