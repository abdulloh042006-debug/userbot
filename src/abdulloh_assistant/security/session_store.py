"""Encrypted-at-rest storage for the Telegram session string."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from abdulloh_assistant.security.crypto import DecryptionError, SecretBox
from abdulloh_assistant.security.fsperms import (
    PRIVATE_FILE_MODE,
    ensure_private_dir,
    is_private,
    write_private_file,
)
from abdulloh_assistant.security.redaction import register_secret

logger = logging.getLogger(__name__)


class EncryptedSessionStore:
    """Persists a Telethon ``StringSession`` string, encrypted, with 0600 permissions."""

    def __init__(self, path: Path, box: SecretBox) -> None:
        self._path = path
        self._box = box

    def exists(self) -> bool:
        return self._path.is_file()

    def save(self, session_string: str) -> None:
        if not session_string:
            raise ValueError("refusing to store an empty session")
        register_secret(session_string)
        ensure_private_dir(self._path.parent)
        write_private_file(self._path, self._box.encrypt(session_string.encode()))

    def load(self) -> str | None:
        if not self.exists():
            return None
        if not is_private(self._path):
            os.chmod(self._path, PRIVATE_FILE_MODE)
            logger.warning("session file permissions were too open; tightened to 0600")
        plaintext = self._box.decrypt(self._path.read_bytes())
        try:
            session = plaintext.decode()
        except UnicodeDecodeError:
            raise DecryptionError("stored session is corrupted") from None
        register_secret(session)
        return session

    def delete(self) -> None:
        self._path.unlink(missing_ok=True)
