import os
import struct

import pytest
from cryptography.fernet import Fernet

from abdulloh_assistant.security.crypto import (
    DecryptionError,
    SecretBox,
    decrypt_file,
    encrypt_file,
)

SECRET = "k" * 48


def test_secretbox_roundtrip_and_wrong_key():
    key = Fernet.generate_key()
    token = SecretBox(key).encrypt(b"hello")
    assert b"hello" not in token
    assert SecretBox(key).decrypt(token) == b"hello"
    with pytest.raises(DecryptionError):
        SecretBox(Fernet.generate_key()).decrypt(token)


def test_secretbox_tamper_detected():
    box = SecretBox(Fernet.generate_key())
    token = bytearray(box.encrypt(b"hello"))
    token[-3] ^= 1
    with pytest.raises(DecryptionError):
        box.decrypt(bytes(token))


def test_secretbox_key_rotation():
    old, new = Fernet.generate_key(), Fernet.generate_key()
    token = SecretBox(old).encrypt(b"x")
    assert SecretBox([new, old]).decrypt(token) == b"x"
    with pytest.raises(DecryptionError):
        SecretBox(new).decrypt(token)


def test_secretbox_rejects_invalid_key():
    with pytest.raises(ValueError):
        SecretBox("not-a-key")
    with pytest.raises(ValueError):
        SecretBox([])


@pytest.fixture
def plain(tmp_path):
    p = tmp_path / "dump.sql"
    p.write_bytes(os.urandom(100) + b"PLAINTEXT-MARKER" + os.urandom(100))
    return p


def test_backup_roundtrip_multi_chunk(tmp_path, plain):
    enc, out = tmp_path / "dump.enc", tmp_path / "restored.sql"
    encrypt_file(plain, enc, SECRET, chunk_size=16)
    assert b"PLAINTEXT-MARKER" not in enc.read_bytes()
    assert oct(enc.stat().st_mode & 0o777) == "0o600"
    decrypt_file(enc, out, SECRET)
    assert out.read_bytes() == plain.read_bytes()
    assert oct(out.stat().st_mode & 0o777) == "0o600"


def test_backup_empty_file_roundtrip(tmp_path):
    src, enc, out = tmp_path / "e", tmp_path / "e.enc", tmp_path / "e.out"
    src.write_bytes(b"")
    encrypt_file(src, enc, SECRET)
    decrypt_file(enc, out, SECRET)
    assert out.read_bytes() == b""


def test_backup_exact_chunk_boundary(tmp_path):
    src, enc, out = tmp_path / "s", tmp_path / "s.enc", tmp_path / "s.out"
    src.write_bytes(b"A" * 64)
    encrypt_file(src, enc, SECRET, chunk_size=16)
    decrypt_file(enc, out, SECRET)
    assert out.read_bytes() == src.read_bytes()


def test_wrong_key_fails_and_leaves_nothing(tmp_path, plain):
    enc, out = tmp_path / "d.enc", tmp_path / "d.out"
    encrypt_file(plain, enc, SECRET, chunk_size=32)
    with pytest.raises(DecryptionError):
        decrypt_file(enc, out, "z" * 48)
    assert not out.exists()
    assert not list(tmp_path.glob(".*.tmp"))


def test_bit_flip_detected(tmp_path, plain):
    enc, out = tmp_path / "d.enc", tmp_path / "d.out"
    encrypt_file(plain, enc, SECRET, chunk_size=32)
    data = bytearray(enc.read_bytes())
    data[60] ^= 0xFF
    enc.write_bytes(bytes(data))
    with pytest.raises(DecryptionError):
        decrypt_file(enc, out, SECRET)
    assert not out.exists()


def test_truncation_at_frame_boundary_detected(tmp_path, plain):
    enc, out = tmp_path / "d.enc", tmp_path / "d.out"
    encrypt_file(plain, enc, SECRET, chunk_size=64)  # 216 bytes -> 4 frames
    data = enc.read_bytes()
    # drop the last frame entirely (header 28 bytes, frames of 5+len)
    offset, last_start = 28, 28
    while offset < len(data):
        last_start = offset
        _, length = struct.unpack(">BI", data[offset : offset + 5])
        offset += 5 + length
    enc.write_bytes(data[:last_start])
    with pytest.raises(DecryptionError):
        decrypt_file(enc, out, SECRET)
    assert not out.exists()


def test_trailing_data_and_bad_header_detected(tmp_path, plain):
    enc, out = tmp_path / "d.enc", tmp_path / "d.out"
    encrypt_file(plain, enc, SECRET)
    enc.write_bytes(enc.read_bytes() + b"x")
    with pytest.raises(DecryptionError):
        decrypt_file(enc, out, SECRET)
    enc.write_bytes(b"not a backup at all, definitely")
    with pytest.raises(DecryptionError):
        decrypt_file(enc, out, SECRET)


def test_encrypt_failure_cleans_temp(tmp_path):
    with pytest.raises(FileNotFoundError):
        encrypt_file(tmp_path / "missing", tmp_path / "out.enc", SECRET)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError):
        encrypt_file(tmp_path / "missing", tmp_path / "out.enc", SECRET, chunk_size=0)
