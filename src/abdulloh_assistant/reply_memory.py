"""Scoped and encrypted short-term state; no Telegram backfill."""
from __future__ import annotations

import base64
import hmac
import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)
HISTORY_TTL = 7 * 86400
CONSENT_TTL = 30 * 86400
NOTICE_TTL = 3600
HISTORY_COUNT = 12


class ReplyMemory:
    def __init__(self, path: Path, key: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600, exist_ok=True)
        self._path = path
        master = base64.urlsafe_b64decode(key)
        self._cipher = Fernet(base64.urlsafe_b64encode(
            hmac.digest(master, b"userbot reply memory v1", "sha256")
        ))
        self._signature_key = hmac.digest(master, b"userbot reply dedup v1", "sha256")
        with self._db() as db:
            db.executescript("""
                PRAGMA secure_delete=ON;
                CREATE TABLE IF NOT EXISTS consent (
                    scope TEXT PRIMARY KEY, notice REAL NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history (
                    scope TEXT, id INTEGER, role TEXT, body BLOB, at REAL,
                    PRIMARY KEY(scope, id)
                );
                CREATE TABLE IF NOT EXISTS throttle (
                    scope TEXT PRIMARY KEY, id INTEGER, at REAL, signature BLOB
                );
                CREATE TABLE IF NOT EXISTS burst (
                    scope TEXT PRIMARY KEY, count INTEGER, at REAL
                );
            """)
        self.prune()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, timeout=0.3)) as db, db:
            db.execute("PRAGMA secure_delete=ON")
            yield db

    def prune(self) -> None:
        now = time.time()
        with self._db() as db:
            db.execute("DELETE FROM consent WHERE max(expires, notice + ?) <= ?", (NOTICE_TTL, now))
            db.execute(
                "DELETE FROM history WHERE at <= ? OR scope NOT IN "
                "(SELECT scope FROM consent WHERE expires > ?)", (now - HISTORY_TTL, now),
            )
            db.execute("DELETE FROM throttle WHERE at <= ?", (now - HISTORY_TTL,))
            db.execute("DELETE FROM burst WHERE at <= ?", (now - HISTORY_TTL,))

    def noticed(self, scope: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT notice FROM consent WHERE scope=?", (scope,)).fetchone()
        return bool(row and row[0] + NOTICE_TTL > time.time())

    def notice(self, scope: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO consent VALUES (?, ?, 0) "
                "ON CONFLICT(scope) DO UPDATE SET notice=excluded.notice", (scope, time.time()),
            )

    def agree(self, scope: str) -> bool:
        with self._db() as db:
            now = time.time()
            return db.execute(
                "UPDATE consent SET expires=?, notice=0 WHERE scope=? AND notice > ?",
                (now + CONSENT_TTL, scope, now - NOTICE_TTL),
            ).rowcount == 1

    def allowed(self, scope: str) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT 1 FROM consent WHERE scope=? AND expires>?", (scope, time.time())
            ).fetchone()
        return row is not None

    def erase(self, scope: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM consent WHERE scope=?", (scope,))
            db.execute("DELETE FROM history WHERE scope=?", (scope,))
            db.execute("UPDATE throttle SET signature=? WHERE scope=?", (b"", scope))
            db.execute("DELETE FROM burst WHERE scope=?", (scope,))
            # Keep message id/time only to suppress Telegram replay.

    def erase_connection(self, connection_id: str) -> None:
        prefix = f"{connection_id}:"
        with self._db() as db:
            for row in db.execute("SELECT scope FROM consent").fetchall():
                scope = str(row[0])
                if scope.startswith(prefix):
                    db.execute("DELETE FROM consent WHERE scope=?", (scope,))
                    db.execute("DELETE FROM history WHERE scope=?", (scope,))
                    db.execute("UPDATE throttle SET signature=? WHERE scope=?", (b"", scope))
                    db.execute("DELETE FROM burst WHERE scope=?", (scope,))

    def add(self, scope: str, ident: int, role: str, text: str) -> None:
        if not self.allowed(scope):
            return
        with self._db() as db:
            db.execute(
                "INSERT INTO history VALUES (?, ?, ?, ?, ?) ON CONFLICT(scope, id) "
                "DO UPDATE SET role=excluded.role,body=excluded.body,at=excluded.at",
                (scope, ident, role, self._cipher.encrypt(text[:600].encode()), time.time()),
            )
            db.execute(
                "DELETE FROM history WHERE scope=? AND id NOT IN "
                "(SELECT id FROM history WHERE scope=? ORDER BY id DESC LIMIT ?)",
                (scope, scope, HISTORY_COUNT),
            )

    def delete(self, scope: str, ids: set[int]) -> None:
        with self._db() as db:
            db.executemany("DELETE FROM history WHERE scope=? AND id=?", [(scope, i) for i in ids])

    def history(self, scope: str) -> list[dict[str, str]]:
        if not self.allowed(scope):
            return []
        with self._db() as db:
            rows = db.execute(
                "SELECT role,body FROM history WHERE scope=? AND at>? ORDER BY id",
                (scope, time.time() - HISTORY_TTL),
            ).fetchall()
        history = []
        try:
            for role, ciphertext in rows:
                history.append({"role": role, "text": self._cipher.decrypt(ciphertext).decode()})
        except InvalidToken:
            logger.warning("Reply context key mismatch; skipping context")
            return []
        return history

    def mark_owner_reply(self, scope: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM burst WHERE scope=?", (scope,))

    def recently_replied(self, scope: str, ident: int) -> bool:
        with self._db() as db:
            row = db.execute("SELECT id,at FROM throttle WHERE scope=?", (scope,)).fetchone()
            burst = db.execute("SELECT count,at FROM burst WHERE scope=?", (scope,)).fetchone()
        now = time.time()
        return bool(
            row and (ident <= row[0] or now - row[1] < 600)
            or burst and burst[0] >= 2 and now - burst[1] < 86400
        )

    def reserve(self, scope: str, ident: int, signature: str) -> bool:
        # Reserve before sending. On ambiguous network failure don't retry.
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id,at,signature FROM throttle WHERE scope=?", (scope,)
            ).fetchone()
            fingerprint = hmac.digest(
                self._signature_key, f"{scope}\0{signature}".encode(), "sha256"
            )
            if row and (
                ident <= row[0] or now - row[1] < 600
                or now - row[1] < 86400 and hmac.compare_digest(row[2], fingerprint)
            ):
                return False
            burst = db.execute("SELECT count,at FROM burst WHERE scope=?", (scope,)).fetchone()
            count = burst[0] if burst and now - burst[1] < 86400 else 0
            if count >= 2:
                return False
            db.execute(
                "INSERT OR REPLACE INTO throttle VALUES (?, ?, ?, ?)",
                (scope, ident, now, fingerprint),
            )
            db.execute(
                "INSERT OR REPLACE INTO burst VALUES (?, ?, ?)", (scope, count + 1, now)
            )
            return True
