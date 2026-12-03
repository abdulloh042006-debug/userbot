"""Encryption primitives.

* ``SecretBox`` - Fernet (AES-128-CBC + HMAC-SHA256) for small secrets such as the
  Telegram session. Accepts several keys so keys can be rotated (first encrypts, all
  decrypt).
* ``encrypt_file`` / ``decrypt_file`` - streaming AES-256-GCM for database backups.
  Format: MAGIC | salt(16) | nonce_prefix(4) | frames. Each frame is
  ``final_flag(1) | length(4) | ciphertext+tag``. The nonce is prefix+counter and the
  AAD binds counter and final flag, so reordering, truncation, extension and bit flips
  are all detected. Output is written to a temp file and only moved into place after
  full authentication; failures never leave partial plaintext behind.

The backup secret must be high-entropy (use ``security.keygen``); HKDF is not a
password-stretching KDF.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Sequence
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_FILE_MODE = 0o600
_MAGIC = b"ABDBK1\x00\x00"
_SALT_LEN = 16
_PREFIX_LEN = 4
_HEADER_LEN = len(_MAGIC) + _SALT_LEN + _PREFIX_LEN
_FRAME = struct.Struct(">BI")
_TAG_LEN = 16
_HKDF_INFO = b"abdulloh-assistant/backup/v1"
DEFAULT_CHUNK_SIZE = 1024 * 1024
MAX_CHUNK_SIZE = 64 * 1024 * 1024


class SecurityError(Exception):
    """Base class for security-layer failures (messages never contain secrets)."""


class DecryptionError(SecurityError):
    """Data is corrupt, tampered with, or encrypted with a different key."""


class SecretBox:
    def __init__(self, keys: str | bytes | Sequence[str | bytes]) -> None:
        key_list = [keys] if isinstance(keys, str | bytes) else list(keys)
        if not key_list:
            raise ValueError("at least one key is required")
        self._fernet = MultiFernet([Fernet(k) for k in key_list])

    def encrypt(self, data: bytes) -> bytes:
        return self._fernet.encrypt(data)

    def decrypt(self, token: bytes) -> bytes:
        try:
            return self._fernet.decrypt(token)
        except InvalidToken:
            raise DecryptionError("unable to decrypt: wrong key or corrupted data") from None


def _derive_key(secret: str, salt: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=_HKDF_INFO).derive(
        secret.encode()
    )


def _nonce(prefix: bytes, counter: int) -> bytes:
    return prefix + counter.to_bytes(8, "big")


def _aad(counter: int, final: bool) -> bytes:
    return _MAGIC + counter.to_bytes(8, "big") + (b"\x01" if final else b"\x00")


def _tmp_path(destination: Path) -> Path:
    return destination.with_name(f".{destination.name}.{os.getpid()}.tmp")


def encrypt_file(
    source: Path, destination: Path, secret: str, *, chunk_size: int = DEFAULT_CHUNK_SIZE
) -> None:
    if not 0 < chunk_size <= MAX_CHUNK_SIZE:
        raise ValueError("invalid chunk_size")
    salt, prefix = os.urandom(_SALT_LEN), os.urandom(_PREFIX_LEN)
    aead = AESGCM(_derive_key(secret, salt))
    tmp = _tmp_path(destination)
    try:
        with source.open("rb") as fin:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
            with os.fdopen(fd, "wb") as fout:
                fout.write(_MAGIC + salt + prefix)
                counter = 0
                chunk = fin.read(chunk_size)
                while True:
                    following = fin.read(chunk_size)
                    final = not following
                    ciphertext = aead.encrypt(_nonce(prefix, counter), chunk, _aad(counter, final))
                    fout.write(_FRAME.pack(1 if final else 0, len(ciphertext)))
                    fout.write(ciphertext)
                    if final:
                        break
                    chunk, counter = following, counter + 1
                fout.flush()
                os.fsync(fout.fileno())
        os.replace(tmp, destination)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def decrypt_file(source: Path, destination: Path, secret: str) -> None:
    tmp = _tmp_path(destination)
    try:
        with source.open("rb") as fin:
            header = fin.read(_HEADER_LEN)
            if len(header) != _HEADER_LEN or not header.startswith(_MAGIC):
                raise DecryptionError("not a valid encrypted backup")
            salt = header[len(_MAGIC) : len(_MAGIC) + _SALT_LEN]
            prefix = header[len(_MAGIC) + _SALT_LEN :]
            aead = AESGCM(_derive_key(secret, salt))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
            with os.fdopen(fd, "wb") as fout:
                counter = 0
                while True:
                    frame_header = fin.read(_FRAME.size)
                    if len(frame_header) != _FRAME.size:
                        raise DecryptionError("backup is truncated")
                    flag, length = _FRAME.unpack(frame_header)
                    if flag not in (0, 1) or not _TAG_LEN <= length <= MAX_CHUNK_SIZE + _TAG_LEN:
                        raise DecryptionError("backup is corrupted")
                    ciphertext = fin.read(length)
                    if len(ciphertext) != length:
                        raise DecryptionError("backup is truncated")
                    final = bool(flag)
                    try:
                        plaintext = aead.decrypt(
                            _nonce(prefix, counter), ciphertext, _aad(counter, final)
                        )
                    except InvalidTag:
                        raise DecryptionError(
                            "authentication failed: wrong key or corrupted backup"
                        ) from None
                    fout.write(plaintext)
                    if final:
                        if fin.read(1):
                            raise DecryptionError("unexpected trailing data")
                        break
                    counter += 1
                fout.flush()
                os.fsync(fout.fileno())
        os.replace(tmp, destination)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
