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

from abdulloh_assistant.reply_policy import memory_keywords, memory_note

logger = logging.getLogger(__name__)
HISTORY_TTL = 7 * 86400
CONSENT_TTL = 30 * 86400
NOTICE_TTL = 3600
HISTORY_COUNT = 12
NOTE_COUNT = 24
RELEVANT_NOTE_COUNT = 3
MEMORY_VERSION = 2
DELETION_COUNT = 256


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
                CREATE TABLE IF NOT EXISTS notes (
                    scope TEXT, id INTEGER, role TEXT, body BLOB, at REAL,
                    PRIMARY KEY(scope, id)
                );
                CREATE TABLE IF NOT EXISTS deleted (
                    scope TEXT, id INTEGER, at REAL, PRIMARY KEY(scope, id)
                );
                CREATE TABLE IF NOT EXISTS throttle (
                    scope TEXT PRIMARY KEY, id INTEGER, at REAL, signature BLOB
                );
                CREATE TABLE IF NOT EXISTS burst (
                    scope TEXT PRIMARY KEY, count INTEGER, at REAL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if not any(row[1] == "accepted" for row in db.execute("PRAGMA table_info(consent)")):
                db.execute("ALTER TABLE consent ADD COLUMN accepted INTEGER NOT NULL DEFAULT 0")
            if db.execute("PRAGMA user_version").fetchone()[0] < MEMORY_VERSION:
                # Earlier notices promised recent context only. Do not repurpose it.
                db.execute("DELETE FROM consent")
                db.execute("DELETE FROM history")
                db.execute("DELETE FROM notes")
                db.execute(f"PRAGMA user_version={MEMORY_VERSION}")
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
            expiry = (now - HISTORY_TTL, now)
            db.execute(
                "DELETE FROM history WHERE at <= ? OR scope NOT IN "
                "(SELECT scope FROM consent WHERE expires > ?)", expiry,
            )
            db.execute(
                "DELETE FROM notes WHERE at <= ? OR scope NOT IN "
                "(SELECT scope FROM consent WHERE expires > ?)", expiry,
            )
            db.execute(
                "DELETE FROM deleted WHERE at <= ? OR scope NOT IN "
                "(SELECT scope FROM consent WHERE expires > ?)", expiry,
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
                "INSERT INTO consent(scope,notice,expires) VALUES (?, ?, 0) "
                "ON CONFLICT(scope) DO UPDATE SET notice=excluded.notice", (scope, time.time()),
            )

    def agree(self, scope: str) -> bool:
        with self._db() as db:
            now = time.time()
            db.execute("BEGIN IMMEDIATE")
            agreed = db.execute(
                "UPDATE consent SET expires=?, notice=0, accepted=? "
                "WHERE scope=? AND notice > ? AND expires<=?",
                (now + CONSENT_TTL, int(now), scope, now - NOTICE_TTL, now),
            ).rowcount == 1
            if agreed:
                self._clear_notes(db, scope)
            return agreed

    def allowed(self, scope: str) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT 1 FROM consent WHERE scope=? AND expires>?", (scope, time.time())
            ).fetchone()
        return row is not None

    def erase(self, scope: str) -> bool:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                "DELETE FROM consent WHERE scope=? AND expires>?", (scope, time.time())
            ).rowcount == 1
            db.execute("DELETE FROM consent WHERE scope=?", (scope,))
            self._clear_notes(db, scope)
            db.execute("UPDATE throttle SET signature=? WHERE scope=?", (b"", scope))
            db.execute("DELETE FROM burst WHERE scope=?", (scope,))
            # Keep message id/time only to suppress Telegram replay.
            return changed

    def erase_connection(self, connection_id: str) -> None:
        prefix = f"{connection_id}:"
        with self._db() as db:
            for row in db.execute("SELECT scope FROM consent").fetchall():
                scope = str(row[0])
                if scope.startswith(prefix):
                    db.execute("DELETE FROM consent WHERE scope=?", (scope,))
                    self._clear_notes(db, scope)
                    db.execute("UPDATE throttle SET signature=? WHERE scope=?", (b"", scope))
                    db.execute("DELETE FROM burst WHERE scope=?", (scope,))

    @staticmethod
    def _clear_notes(db: sqlite3.Connection, scope: str) -> None:
        db.execute("DELETE FROM history WHERE scope=?", (scope,))
        db.execute("DELETE FROM notes WHERE scope=?", (scope,))
        db.execute("DELETE FROM deleted WHERE scope=?", (scope,))

    def add(
        self, scope: str, ident: int, role: str, text: str, *, sent_at: int | None = None,
    ) -> None:
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM consent WHERE scope=? AND expires>? AND accepted<=?",
                (scope, now, int(now) if sent_at is None else sent_at),
            ).fetchone():
                return
            # Telegram may replay an already-archived message. Keep its original timestamp.
            if db.execute(
                "SELECT 1 FROM notes WHERE scope=? AND id=? "
                "UNION ALL SELECT 1 FROM deleted WHERE scope=? AND id=? LIMIT 1",
                (scope, ident, scope, ident),
            ).fetchone():
                return
            db.execute(
                "INSERT INTO history VALUES (?, ?, ?, ?, ?) ON CONFLICT(scope, id) DO NOTHING",
                (
                    scope, ident, role, self._cipher.encrypt(text[:600].encode()),
                    now if sent_at is None else min(now, sent_at),
                ),
            )
            evicted = db.execute(
                "SELECT id,role,body,at FROM history WHERE scope=? "
                "ORDER BY id DESC LIMIT -1 OFFSET ?", (scope, HISTORY_COUNT),
            ).fetchall()
            for old_id, old_role, ciphertext, at in evicted:
                if at <= now - HISTORY_TTL or old_role not in {"owner", "contact"}:
                    continue
                try:
                    note = memory_note(self._cipher.decrypt(ciphertext).decode())
                except InvalidToken:
                    continue
                if note:
                    db.execute(
                        "INSERT OR IGNORE INTO notes VALUES (?, ?, ?, ?, ?)",
                        (scope, old_id, old_role, self._cipher.encrypt(note.encode()), at),
                    )
            db.execute(
                "DELETE FROM history WHERE scope=? AND (at<=? OR id NOT IN "
                "(SELECT id FROM history WHERE scope=? ORDER BY id DESC LIMIT ?))",
                (scope, now - HISTORY_TTL, scope, HISTORY_COUNT),
            )
            db.execute(
                "DELETE FROM notes WHERE scope=? AND (at<=? OR id NOT IN "
                "(SELECT id FROM notes WHERE scope=? ORDER BY id DESC LIMIT ?))",
                (scope, now - HISTORY_TTL, scope, NOTE_COUNT),
            )

    def delete(self, scope: str, ids: set[int]) -> None:
        now = time.time()
        pairs = [(scope, ident) for ident in ids]
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("DELETE FROM history WHERE scope=? AND id=?", pairs)
            db.executemany("DELETE FROM notes WHERE scope=? AND id=?", pairs)
            if db.execute(
                "SELECT 1 FROM consent WHERE scope=? AND expires>?", (scope, now)
            ).fetchone():
                db.executemany(
                    "INSERT OR REPLACE INTO deleted VALUES (?, ?, ?)",
                    [(scope, ident, now) for ident in ids],
                )
                db.execute(
                    "DELETE FROM deleted WHERE scope=? AND id NOT IN "
                    "(SELECT id FROM deleted WHERE scope=? ORDER BY at DESC,id DESC LIMIT ?)",
                    (scope, scope, DELETION_COUNT),
                )

    def relevant_notes(self, scope: str, query: str) -> list[dict[str, str]]:
        keywords = memory_keywords(query)
        if not keywords or not self.allowed(scope):
            return []
        with self._db() as db:
            rows = db.execute(
                "SELECT id,role,body FROM notes WHERE scope=? AND at>? ORDER BY id DESC",
                (scope, time.time() - HISTORY_TTL),
            ).fetchall()
        matches: list[tuple[int, int, str, str]] = []
        seen: set[str] = set()
        for ident, role, ciphertext in rows:
            try:
                note = self._cipher.decrypt(ciphertext).decode()
            except InvalidToken:
                continue
            related = keywords & memory_keywords(note)
            if not related or note.casefold() in seen:
                continue
            seen.add(note.casefold())
            matches.append((len(related), ident, role, note))
        return [
            {"role": role, "text": note}
            for _, _, role, note in sorted(matches, reverse=True)[:RELEVANT_NOTE_COUNT]
        ]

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
