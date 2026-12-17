"""SQLite access and numbered migrations (``PRAGMA user_version``). Plain SQL, no ORM.

One connection shared by all threads behind a lock (``check_same_thread=False``);
writes are tiny and ``synchronous=NORMAL`` in WAL mode, so the event loop never
waits for an fsync. A database newer than the code refuses to open.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

log = logging.getLogger(__name__)

# Tables holding configuration objects in the bootstrap file's shape.
OBJECT_KINDS = ("plugins", "pages", "dashboards", "themes", "schedules", "display_configs")


class StoreUnusable(Exception):
    """The settings database cannot be used (message is safe to print)."""


class SchemaTooNew(StoreUnusable):
    """The database was written by a newer ttywall."""


def _migration_1() -> Sequence[str]:
    stmts = [
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        # one row per section: general, problems, rules, mqtt, auth, backup, viewer
        "CREATE TABLE settings (section TEXT PRIMARY KEY, json TEXT NOT NULL, origin TEXT NOT NULL "
        "CHECK (origin IN ('file','ui')), revision INTEGER NOT NULL DEFAULT 1, updated REAL NOT NULL)",
    ]
    for kind in OBJECT_KINDS:
        stmts.append(
            f"CREATE TABLE {kind} (id TEXT PRIMARY KEY, json TEXT NOT NULL, origin TEXT NOT NULL "
            "CHECK (origin IN ('file','ui')), enabled INTEGER NOT NULL DEFAULT 1, "
            "position INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL)"
        )
    stmts += [
        "CREATE TABLE secrets (kind TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL, "
        "nonce BLOB NOT NULL, ciphertext BLOB NOT NULL, key_id TEXT NOT NULL, updated REAL NOT NULL, "
        "PRIMARY KEY (kind, owner, name))",
        # M8: API-key displays
        "CREATE TABLE displays (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, key_hash TEXT, key_id TEXT, "
        "prev_key_hash TEXT, prev_key_expires REAL, enabled INTEGER NOT NULL DEFAULT 1, dashboard TEXT, "
        "font TEXT, theme TEXT, schedules_on INTEGER NOT NULL DEFAULT 1, last_seen REAL, last_address TEXT, "
        "last_hello TEXT, last_status TEXT, created REAL NOT NULL)",
        "CREATE TABLE pairing (code TEXT PRIMARY KEY, poll_token_hash TEXT NOT NULL, client TEXT, "
        "address TEXT, created REAL NOT NULL, expires REAL NOT NULL)",
        # M7: users and sessions (hashes only)
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
        "password_hash TEXT, role TEXT NOT NULL DEFAULT 'viewer', must_change INTEGER NOT NULL DEFAULT 0, "
        "disabled INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, last_login REAL)",
        "CREATE TABLE identities (provider TEXT NOT NULL, subject TEXT NOT NULL, user_id INTEGER NOT NULL "
        "REFERENCES users(id) ON DELETE CASCADE, PRIMARY KEY (provider, subject))",
        "CREATE TABLE sessions (id_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) "
        "ON DELETE CASCADE, csrf_hash TEXT, created REAL NOT NULL, expires REAL NOT NULL, address TEXT)",
        "CREATE TABLE api_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
        "token_hash TEXT NOT NULL UNIQUE, scope TEXT NOT NULL DEFAULT 'read', user_id INTEGER, "
        "created REAL NOT NULL, last_used REAL, expires REAL)",
        "CREATE TABLE viewer_keys (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
        "public_key TEXT NOT NULL, created REAL NOT NULL)",
        # what the PoC kept in state.json: key 'acks' | 'mute' | 'displays' -> JSON
        "CREATE TABLE runtime (key TEXT PRIMARY KEY, json TEXT NOT NULL, updated REAL NOT NULL)",
        "CREATE TABLE history (revision INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, "
        "summary TEXT NOT NULL, snapshot TEXT NOT NULL)",
        "CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL, "
        "action TEXT NOT NULL, target TEXT, address TEXT)",
        "CREATE INDEX audit_at ON audit (at)",
    ]
    return stmts


# Numbered steps: index + 1 is the schema version reached. Append only.
MIGRATIONS: list[Sequence[str] | None] = [None]
MIGRATIONS[0] = _migration_1()
SCHEMA_VERSION = len(MIGRATIONS)


class Database:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        """``path=None`` or ``":memory:"``: an in-memory database (nothing persists)."""
        self.path = ":memory:" if path in (None, ":memory:") else os.fspath(path)
        if self.path != ":memory:":
            try:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise StoreUnusable(f"cannot create the data directory of {self.path!r}: {e.strerror}") from None
        self._lock = threading.RLock()
        try:
            self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        except sqlite3.Error as e:
            raise StoreUnusable(f"cannot open the settings database {self.path!r}: {e}") from None
        self._conn.row_factory = sqlite3.Row
        try:
            if self.path != ":memory:":
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._migrate()
        except sqlite3.Error as e:
            self._conn.close()
            raise StoreUnusable(f"the settings database {self.path!r} is unusable ({e}): restore a backup "
                                "or move it away to start empty") from None

    # ---- schema -------------------------------------------------------------------

    @property
    def version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self) -> None:
        with self._lock:
            v = self.version
            if v > SCHEMA_VERSION:
                self._conn.close()
                raise SchemaTooNew(
                    f"the database {self.path!r} has schema version {v}, but this ttywall only knows up to "
                    f"{SCHEMA_VERSION}. It was written by a newer ttywall: upgrade, or restore a backup."
                )
            if 0 < v < SCHEMA_VERSION and self.path != ":memory:":
                self._pre_migration_backup(v)
            for step in range(v, SCHEMA_VERSION):
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in MIGRATIONS[step] or ():
                        self._conn.execute(stmt)
                    self._conn.execute(f"PRAGMA user_version = {step + 1}")
                    self._conn.execute("COMMIT")
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                log.info("settings database migrated to schema %d", step + 1)

    def _pre_migration_backup(self, v: int) -> None:
        """16.2: a database-only backup in ``<data dir>/backups`` before the schema changes. If it cannot be made
        the migration does not run (the database stays as it was)."""
        from ttywall.settings import backup

        try:
            backup.pre_migration(self, v)
        except Exception as e:  # noqa: BLE001
            self._conn.close()
            raise StoreUnusable(f"cannot make the backup before migrating the database from schema {v} "
                                f"({type(e).__name__}); nothing was changed") from None

    def snapshot_to(self, dest: sqlite3.Connection) -> None:
        """A consistent copy of the whole database into ``dest`` (SQLite's online backup API)."""
        with self._lock:
            self._conn.backup(dest)

    # ---- access -------------------------------------------------------------------

    def query(self, sql: str, params: Sequence | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: Sequence | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: Sequence | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction (re-entrant: an inner use joins the outer one)."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A consistent read view across several queries (joins an open transaction)."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN DEFERRED")
            try:
                yield self._conn
            finally:
                if self._conn.in_transaction:
                    self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
