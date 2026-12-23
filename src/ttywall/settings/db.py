"""SQLite access and numbered migrations (``PRAGMA user_version``). Plain SQL, no ORM.

One connection shared by all threads behind a lock (``check_same_thread=False``);
writes are tiny and ``synchronous=NORMAL`` in WAL mode, so the event loop never
waits for an fsync. A database newer than the code refuses to open.
"""

from __future__ import annotations

import logging
import os
import re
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


NETWORK_FS = ("nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "9p", "ncpfs", "afs", "ceph", "glusterfs")


def _unescape_mount(field: str) -> str:
    """/proc/mounts writes a space as ``\\040`` (octal)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def network_fs_of(path: str | os.PathLike[str], mounts_file: str = "/proc/mounts") -> str | None:
    """The network file system type (``nfs4``, ``cifs``, ...) the path lives on, from the longest matching
    mount point in ``mounts_file``; None for a local file system or when the file cannot be read."""
    try:
        target = os.path.realpath(path)
        lines = Path(mounts_file).read_text(errors="replace").splitlines()
    except OSError:
        return None
    best, best_type = "", None
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mp = _unescape_mount(parts[1]).rstrip("/") or "/"
        if (target == mp or mp == "/" or target.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
            best, best_type = mp, parts[2]
    if best_type and (best_type.lower() in NETWORK_FS or best_type.lower().startswith(("nfs", "smb", "cifs"))):
        return best_type
    return None


def _newest_backup(data_dir: Path) -> str | None:
    try:
        from .backup import BACKUP_DIR, valid_name, _order
        names = [p.name for p in (data_dir / BACKUP_DIR).iterdir() if p.is_file() and valid_name(p.name)]
    except OSError:
        return None
    return max(names, key=_order) if names else None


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
# #192: a keyboard mode per SSH viewer key; existing and new keys are view-only ('off') until an admin sets one
MIGRATIONS.append(("ALTER TABLE viewer_keys ADD COLUMN keyboard TEXT NOT NULL DEFAULT 'off'",))
# #151: inbound webhooks (objects like the others)
MIGRATIONS.append(("CREATE TABLE webhooks (id TEXT PRIMARY KEY, json TEXT NOT NULL, origin TEXT NOT NULL "
                   "CHECK (origin IN ('file','ui')), enabled INTEGER NOT NULL DEFAULT 1, "
                   "position INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL)",))
# #283: uploaded still pictures (core/pictures.py): part of the database, so a backup holds them. ``data``
# is the last column: SQLite walks every page of a blob to reach a column behind it, and the list never needs the blob
MIGRATIONS.append(("CREATE TABLE pictures (name TEXT PRIMARY KEY, width INTEGER NOT NULL, height INTEGER NOT NULL, "
                   "updated REAL NOT NULL, data BLOB NOT NULL)",))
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
                self._integrity_check()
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
            raise StoreUnusable(f"the settings database {self.path!r} is unusable ({e}): "
                                f"{self._backup_hint()}; or move it away to start empty") from None
        except StoreUnusable:
            self._conn.close()
            raise

    def _integrity_check(self) -> None:
        """Warn about a network file system, then ``PRAGMA quick_check`` (skipped for a new, empty file)."""
        data_dir = Path(self.path).parent
        fs = network_fs_of(data_dir)
        if fs:
            log.warning("the data directory %s is on a network file system (%s): SQLite in WAL mode is not "
                        "safe there and the database can get corrupted; use a local volume", data_dir, fs)
        if self._conn.execute("PRAGMA user_version").fetchone()[0] == 0 and not Path(self.path).stat().st_size:
            return
        res = [r[0] for r in self._conn.execute("PRAGMA quick_check").fetchall()]
        if res == ["ok"]:
            return
        raise StoreUnusable(f"the settings database {self.path!r} is damaged ({'; '.join(res[:3])}): "
                            f"{self._backup_hint()}; or move the database away to start empty")

    def _backup_hint(self) -> str:
        d = Path(self.path).parent
        newest = _newest_backup(d)
        if newest:
            return f"the newest backup is {d / 'backups' / newest} (restore it with `ttywall backup restore`)"
        return f"no backup exists in {d / 'backups'}"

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
