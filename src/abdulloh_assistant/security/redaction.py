"""Secret redaction for logs and audit details.

Two layers: (1) exact secrets registered at runtime (session string, 2FA password,
verification code), (2) pattern-based scrubbing for common credential shapes.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping

REDACTED = "[REDACTED]"
_MAX_DEPTH = 8

_EXACT_SENSITIVE_KEYS = frozenset(
    {"code", "login_code", "verification_code", "phone_code", "phone_code_hash", "2fa", "dsn"}
)
_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_hash",
    "api_key",
    "session_string",
    "encryption_key",
    "database_url",
    "credential",
)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # scheme://user:password@host
    (
        re.compile(r"(?P<s>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<u>[^:/\s@]+):[^@\s]+@"),
        r"\g<s>\g<u>:[REDACTED]@",
    ),
    # Telegram bot token
    (re.compile(r"(?<!\w)\d{6,12}:[A-Za-z0-9_-]{30,}(?!\w)"), REDACTED),
    # Fernet key (44 chars incl. '=')
    (re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}=(?![A-Za-z0-9=])"), REDACTED),
    # Telegram api_hash (32 hex)
    (re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32}(?![0-9A-Za-z])"), REDACTED),
    # Any long opaque token (e.g. Telethon StringSession)
    (re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_-]{100,}={0,2}"), REDACTED),
    # key=value for sensitive names
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api_hash|api_key|verification_code"
            r"|login_code|phone_code_hash|code)\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
        r"\1\2[REDACTED]",
    ),
]

_secrets: set[str] = set()
_lock = threading.Lock()


def register_secret(value: str, *, min_length: int = 4) -> None:
    """Make ``value`` redacted everywhere from now on (idempotent)."""
    if len(value) >= min_length:
        with _lock:
            _secrets.add(value)


def unregister_secret(value: str) -> None:
    with _lock:
        _secrets.discard(value)


def redact(text: str) -> str:
    if not text:
        return text
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for secret in known:
        text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def is_sensitive_key(name: str) -> bool:
    lowered = name.lower()
    return lowered in _EXACT_SENSITIVE_KEYS or any(p in lowered for p in _SENSITIVE_KEY_PARTS)


def sanitize_value(key: str, value: object, _depth: int = 0) -> object:
    """Return a JSON-safe copy of ``value`` with secrets removed."""
    if is_sensitive_key(key):
        return REDACTED
    if _depth >= _MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {str(k): sanitize_value(str(k), v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [sanitize_value(key, v, _depth + 1) for v in value]
    return redact(str(value))


def sanitize_details(details: Mapping[str, object]) -> dict[str, object]:
    """Sanitise a dict destined for ``audit_logs.details``."""
    return {str(k): sanitize_value(str(k), v) for k, v in details.items()}
