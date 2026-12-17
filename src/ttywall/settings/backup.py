"""Backups and restore (design sections 16.2 to 16.4).

A backup is one zip, ``ttywall-backup-<UTC time>[-kind].zip`` (mode 0600):

* ``manifest.json``  version, schema version, time, instance id, kind, what is included, key wrapping, db hash
* ``ttywall.db``     a consistent snapshot (SQLite online backup) without ``sessions``, ``pairing`` and ``audit``
* ``keys.enc``       only when a passphrase was given: the master key, the TLS key pair and the SSH host key,
                     encrypted with a key derived from the passphrase (scrypt, AES-256-GCM)

The master key and private keys are never written unwrapped. A restore checks the archive completely (zip
structure and CRCs, manifest, schema version, SHA-256, ``PRAGMA integrity_check``, passphrase) BEFORE anything
in the data directory is touched; the verified result is *staged* and then swapped in by renames with
roll-back (``apply_staged``). A running server stages and then exits; the swap happens after its last write to
the database, and again at the next start if it did not (nothing is lost either way).

Errors are ``BackupError`` with a stable ``code`` and a message that never contains a secret.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ttywall import __version__

log = logging.getLogger("ttywall.backup")

BACKUP_DIR = "backups"
PREFIX = "ttywall-backup-"
KINDS = ("manual", "scheduled", "premigration", "prerestore")
KEEP = {"premigration": 3, "prerestore": 5}  # manual ones stay until deleted; scheduled: the setting
FORMAT = 1
STRIPPED_TABLES = ("sessions", "pairing", "audit")
MEMBERS = frozenset({"manifest.json", "ttywall.db", "keys.enc"})
MAX_MEMBER = 256 * 1024 * 1024  # uncompressed size of one member (zip bombs); a real database is a few MiB
MAX_UPLOAD = 256 * 1024 * 1024
MIN_PASSPHRASE = 8
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1
_AAD = b"ttywall-backup-keys-v1"
# key files that may travel in keys.enc and where they live in the data directory
KEY_FILES = ("secret.key", "tls/server.crt", "tls/server.key", "ssh_host_key")
_NAME_RE = re.compile(r"^ttywall-backup-(\d{8}T\d{6}Z)(?:-(scheduled|premigration|prerestore))?(?:-(\d+))?\.zip$")
STAGED, UNDO, READY = ".restore-staged", ".restore-undo", "READY"

# settings of the schedule: ``meta`` rows (not part of the configuration export)
DEFAULTS = {"enabled": True, "time": "03:00", "keep": 7}


class BackupError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


# ---- locations ------------------------------------------------------------------------------


def backups_dir(data_dir: str | os.PathLike[str], create: bool = True) -> Path:
    d = Path(data_dir) / BACKUP_DIR
    if create:
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        _same_owner(d, Path(data_dir))
    return d


def _same_owner(path: Path, ref: Path) -> None:
    """``ttywall backup`` run as root (``docker exec``) next to a server that runs as uid 10001: what it writes
    gets the owner of the directory it is in, so the server can still list, read and prune it."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            st = os.stat(ref)
            if (st.st_uid, st.st_gid) != (0, 0):
                os.chown(path, st.st_uid, st.st_gid)
        except OSError:
            pass


def _stamp(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name))


def _order(name: str) -> tuple[str, int]:
    m = _NAME_RE.match(name)
    return (m.group(1), int(m.group(3) or 1)) if m else ("", 0)


def kind_of(name: str) -> str:
    m = _NAME_RE.match(name)
    return (m.group(2) or "manual") if m else "manual"


def _write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _same_owner(tmp, path.parent)
    os.replace(tmp, path)


def _new_path(d: Path, kind: str) -> Path:
    base = PREFIX + _stamp() + ("" if kind == "manual" else f"-{kind}")
    p = d / (base + ".zip")
    n = 1
    while p.exists():
        n += 1
        p = d / f"{base}-{n}.zip"
    return p


# ---- building an archive ------------------------------------------------------------------------


def _snapshot(source: Callable[[sqlite3.Connection], None]) -> tuple[bytes, int, str]:
    """(database image, schema version, instance id): consistent, minus sessions/pairing/audit, defragmented."""
    mem = sqlite3.connect(":memory:", isolation_level=None)
    try:
        source(mem)
        have = {r[0] for r in mem.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in STRIPPED_TABLES:
            if t in have:
                mem.execute(f"DELETE FROM {t}")
        mem.execute("VACUUM")
        version = int(mem.execute("PRAGMA user_version").fetchone()[0])
        row = mem.execute("SELECT value FROM meta WHERE key='instance_id'").fetchone() if "meta" in have else None
        return mem.serialize(), version, (row[0] if row else "")
    finally:
        mem.close()


def _derive(passphrase: str, salt: bytes, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=256 * 1024 * 1024)


def _wrap(passphrase: str, files: dict[str, bytes]) -> tuple[dict[str, Any], bytes]:
    salt, nonce = os.urandom(16), os.urandom(12)
    payload = json.dumps({"files": {k: base64.b64encode(v).decode() for k, v in files.items()}}).encode()
    blob = AESGCM(_derive(passphrase, salt)).encrypt(nonce, payload, _AAD)
    return ({"kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "cipher": "aes-256-gcm",
             "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode()}, blob)


def _unwrap(passphrase: str, wrap: dict[str, Any], blob: bytes) -> dict[str, bytes]:
    try:
        n, r, p = int(wrap["n"]), int(wrap["r"]), int(wrap["p"])
        if wrap.get("kdf") != "scrypt" or not (2**10 <= n <= 2**16) or r > 16 or p > 4:
            raise ValueError
        key = _derive(passphrase, base64.b64decode(wrap["salt"]), n, r, p)
        payload = AESGCM(key).decrypt(base64.b64decode(wrap["nonce"]), blob, _AAD)
        files = json.loads(payload)["files"]
        out = {k: base64.b64decode(v) for k, v in files.items()}
    except (InvalidTag, KeyError):
        raise BackupError("wrong_passphrase", "the passphrase is wrong (or the key part of the backup is damaged)") from None
    except (ValueError, TypeError, AttributeError):
        raise BackupError("bad_archive", "the key part of the backup is not valid") from None
    if not set(out) <= set(KEY_FILES):
        raise BackupError("bad_archive", "the key part of the backup holds unexpected files")
    return out


def collect_key_files(data_dir: str | os.PathLike[str] | None, box: Any) -> dict[str, bytes]:
    """The files a wrapped backup carries: the master key (whatever its source), TLS pair, SSH host key."""
    files: dict[str, bytes] = {}
    if box is not None:
        files["secret.key"] = base64.urlsafe_b64encode(box.export_key()).rstrip(b"=") + b"\n"
    if data_dir:
        for name in KEY_FILES[1:]:
            p = Path(data_dir) / name
            if p.is_file():
                files[name] = p.read_bytes()
    return files


def build_archive(source: Callable[[sqlite3.Connection], None], *, kind: str, data_dir: str | os.PathLike[str] | None,
                  passphrase: str | None = None, box: Any = None, now: float | None = None) -> bytes:
    if kind not in KINDS:
        raise ValueError(kind)
    if passphrase is not None and len(passphrase) < MIN_PASSPHRASE:
        raise BackupError("weak_passphrase", f"the passphrase needs at least {MIN_PASSPHRASE} characters")
    db, schema, instance = _snapshot(source)
    manifest: dict[str, Any] = {
        "format": FORMAT, "app": "ttywall", "app_version": __version__, "schema": schema, "kind": kind,
        "created": _stamp(now), "created_epoch": int(time.time() if now is None else now), "instance_id": instance,
        "db_sha256": hashlib.sha256(db).hexdigest(), "keys": False,
        "key_id": box.key_id if box is not None else None,
    }
    keys_blob = None
    if passphrase:
        files = collect_key_files(data_dir, box)
        manifest["keys"] = sorted(files)
        manifest["keys_wrap"], keys_blob = _wrap(passphrase, files)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1, sort_keys=True))
        z.writestr("ttywall.db", db)
        if keys_blob is not None:
            z.writestr("keys.enc", keys_blob)
    return out.getvalue()


def create_backup(source: Callable[[sqlite3.Connection], None], data_dir: str | os.PathLike[str], *,
                  kind: str = "manual", passphrase: str | None = None, box: Any = None, keep: int | None = None) -> Path:
    """Write a backup into ``<data dir>/backups`` and prune the kind's retention. Returns its path."""
    data = build_archive(source, kind=kind, data_dir=data_dir, passphrase=passphrase, box=box)
    d = backups_dir(data_dir)
    path = _new_path(d, kind)
    _write_private(path, data)
    limit = keep if keep is not None else KEEP.get(kind)
    if limit:
        prune(data_dir, kind, limit)
    return path


def from_db(db: Any) -> Callable[[sqlite3.Connection], None]:
    return db.snapshot_to


def from_file(path: str | os.PathLike[str]) -> Callable[[sqlite3.Connection], None]:
    def src(dst: sqlite3.Connection) -> None:
        c = sqlite3.connect(os.fspath(path))
        try:
            c.backup(dst)
        finally:
            c.close()
    return src


def pre_migration(db: Any, from_version: int) -> Path:
    path = create_backup(from_db(db), Path(db.path).parent, kind="premigration")
    log.info("backup before migrating the database from schema %d: %s", from_version, path.name)
    return path


# ---- listing, pruning ---------------------------------------------------------------------------


def list_backups(data_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    d = backups_dir(data_dir, create=False)
    out: list[dict[str, Any]] = []
    if not d.is_dir():
        return out
    for p in d.iterdir():
        if not (p.is_file() and valid_name(p.name)):
            continue
        st = p.stat()
        info: dict[str, Any] = {"name": p.name, "kind": kind_of(p.name), "size": st.st_size, "mtime": st.st_mtime,
                                "schema": None, "keys": False, "readable": False}
        try:
            with zipfile.ZipFile(p) as z:
                m = json.loads(z.read("manifest.json"))
            info.update(schema=m.get("schema"), keys=bool(m.get("keys")), readable=True,
                        created=m.get("created"), version=m.get("app_version"))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            pass
        out.append(info)
    out.sort(key=lambda i: _order(i["name"]), reverse=True)
    return out


def prune(data_dir: str | os.PathLike[str], kind: str, keep: int) -> list[str]:
    gone: list[str] = []
    same = [b for b in list_backups(data_dir) if b["kind"] == kind]
    for b in same[max(keep, 1):]:
        try:
            (backups_dir(data_dir, create=False) / b["name"]).unlink()
            gone.append(b["name"])
        except OSError:
            pass
    return gone


def delete_backup(data_dir: str | os.PathLike[str], name: str) -> None:
    if not valid_name(name):
        raise BackupError("not_found", "no such backup")
    try:
        (backups_dir(data_dir, create=False) / name).unlink()
    except FileNotFoundError:
        raise BackupError("not_found", "no such backup") from None


def read_backup(data_dir: str | os.PathLike[str], name: str) -> bytes:
    if not valid_name(name):
        raise BackupError("not_found", "no such backup")
    try:
        return (backups_dir(data_dir, create=False) / name).read_bytes()
    except FileNotFoundError:
        raise BackupError("not_found", "no such backup") from None


# ---- schedule settings --------------------------------------------------------------------------


def _meta(db: Any, key: str) -> str | None:
    r = db.one("SELECT value FROM meta WHERE key=?", (key,))
    return r["value"] if r else None


def _put_meta(db: Any, key: str, value: str) -> None:
    db.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_schedule(db: Any) -> dict[str, Any]:
    out = dict(DEFAULTS)
    try:
        raw = json.loads(_meta(db, "backup_schedule") or "{}")
    except ValueError:
        raw = {}
    if isinstance(raw, dict):
        out.update({k: raw[k] for k in DEFAULTS if k in raw})
    return out


def validate_schedule(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict) or set(doc) - set(DEFAULTS):
        raise BackupError("invalid", "the backup schedule has: enabled, time (HH:MM), keep")
    out = dict(DEFAULTS)
    out.update(doc)
    if not isinstance(out["enabled"], bool):
        raise BackupError("invalid", "enabled must be true or false")
    if not (isinstance(out["time"], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", out["time"])):
        raise BackupError("invalid", "time must be HH:MM (24 hours)")
    k = out["keep"]
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 365:
        raise BackupError("invalid", "keep must be a number from 1 to 365")
    return out


def set_schedule(db: Any, doc: Any) -> dict[str, Any]:
    out = validate_schedule({**get_schedule(db), **(doc if isinstance(doc, dict) else {"": 1})})
    _put_meta(db, "backup_schedule", json.dumps(out))
    return out


def staleness(db: Any, data_dir: str | os.PathLike[str], now: float | None = None) -> str | None:
    """A warning text when scheduled backups are on and the newest backup is older than two periods (2 days)."""
    sched = get_schedule(db)
    if not sched["enabled"]:
        return None
    now = time.time() if now is None else now
    items = [b for b in list_backups(data_dir) if b["kind"] in ("scheduled", "manual")]
    created = float(_meta(db, "created") or now)
    if now - created < 2 * 86400:
        return None
    newest = max((b["mtime"] for b in items), default=None)
    if newest is None:
        return "No backup exists yet although scheduled backups are on."
    if now - newest > 2 * 86400:
        return f"The newest backup is {int((now - newest) // 86400)} days old (scheduled backups are daily)."
    return None


def due(db: Any, now: datetime) -> bool:
    """Is today's scheduled backup (at ``time``, in the given clock) still to be made?"""
    s = get_schedule(db)
    if not s["enabled"]:
        return False
    hh, mm = (int(x) for x in s["time"].split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return False
    return _meta(db, "backup_last_scheduled") != now.strftime("%Y-%m-%d")


def run_scheduled(db: Any, data_dir: str | os.PathLike[str], now: datetime, box: Any = None) -> Path:
    """``box`` only names the master key in the manifest (``key_id``, for the "needs re-entry" note); no key is written."""
    s = get_schedule(db)
    path = create_backup(from_db(db), data_dir, kind="scheduled", keep=int(s["keep"]), box=box)
    _put_meta(db, "backup_last_scheduled", now.strftime("%Y-%m-%d"))
    return path


async def scheduler_loop(db: Any, data_dir: str, tz_name: Callable[[], str | None], box: Any = None) -> None:
    """Wake every minute; make the day's backup once the set time has passed (also after a restart)."""
    from zoneinfo import ZoneInfo

    while True:
        await asyncio.sleep(60)
        try:
            try:
                tz = ZoneInfo(tz_name() or "UTC")
            except Exception:  # noqa: BLE001
                tz = timezone.utc
            now = datetime.now(tz)
            if await asyncio.to_thread(due, db, now):
                p = await asyncio.to_thread(run_scheduled, db, data_dir, now, box)
                log.info("scheduled backup written: %s", p.name)
        except Exception:  # noqa: BLE001
            log.exception("scheduled backup failed")


# ---- checking an archive ------------------------------------------------------------------------


@dataclass
class Inspected:
    manifest: dict[str, Any]
    db: bytes
    keys: dict[str, bytes] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        m = self.manifest
        return {"created": m.get("created"), "kind": m.get("kind"), "app_version": m.get("app_version"),
                "schema": m.get("schema"), "instance_id": m.get("instance_id"), "includes_keys": sorted(self.keys)}


def inspect(data: bytes, passphrase: str | None = None) -> Inspected:
    """Check an archive completely and return what it holds. Touches nothing."""
    from ttywall.settings.db import SCHEMA_VERSION

    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, EOFError):
        raise BackupError("bad_archive", "this is not a ttywall backup (not a valid zip file, or it is damaged)") from None
    with z:
        names = set(z.namelist())
        if not {"manifest.json", "ttywall.db"} <= names or names - MEMBERS or len(z.namelist()) != len(names):
            raise BackupError("bad_archive", "this is not a ttywall backup (unexpected content)")
        if any(i.file_size > MAX_MEMBER for i in z.infolist()):
            raise BackupError("bad_archive", "the archive is too large to be a ttywall backup")
        try:
            if z.testzip() is not None:
                raise BackupError("corrupt", "the backup is damaged (a part fails its checksum)")
            manifest = json.loads(z.read("manifest.json"))
            db = z.read("ttywall.db")
            blob = z.read("keys.enc") if "keys.enc" in names else None
        except (zipfile.BadZipFile, zlib.error, OSError, EOFError, ValueError):
            raise BackupError("corrupt", "the backup is damaged and cannot be read") from None
    if not isinstance(manifest, dict) or manifest.get("app") != "ttywall" or manifest.get("format") != FORMAT \
            or not isinstance(manifest.get("schema"), int):
        raise BackupError("bad_archive", "this is not a ttywall backup (unknown manifest)")
    if manifest["schema"] > SCHEMA_VERSION:
        raise BackupError("too_new", f"the backup is from a newer ttywall (database schema {manifest['schema']}; "
                                     f"this version knows up to {SCHEMA_VERSION}): upgrade ttywall first")
    if hashlib.sha256(db).hexdigest() != manifest.get("db_sha256"):
        raise BackupError("corrupt", "the database in the backup does not match its checksum: the file is damaged")
    _check_db(db, manifest["schema"])
    keys: dict[str, bytes] = {}
    if manifest.get("keys"):
        if blob is None or not isinstance(manifest.get("keys_wrap"), dict):
            raise BackupError("corrupt", "the backup says it holds keys but they are missing")
        if not passphrase:
            raise BackupError("needs_passphrase", "this backup holds the master key and private keys: enter its passphrase")
        keys = _unwrap(passphrase, manifest["keys_wrap"], blob)
    return Inspected(manifest, db, keys)


def _check_db(db: bytes, schema: int) -> None:
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(db)
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError("corrupt", "the database in the backup fails SQLite's integrity check")
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) != schema:
            raise BackupError("corrupt", "the database version does not match the manifest")
        conn.execute("SELECT count(*) FROM meta").fetchone()
        conn.execute("SELECT count(*) FROM settings").fetchone()
    except sqlite3.Error:
        raise BackupError("corrupt", "the database in the backup cannot be read") from None
    finally:
        conn.close()


# ---- restoring ----------------------------------------------------------------------------------


def stage_restore(data_dir: str | os.PathLike[str], ins: Inspected) -> None:
    """Write the verified archive's content next to the data (not into it) and mark it complete."""
    dd = Path(data_dir)
    staged = dd / STAGED
    shutil.rmtree(staged, ignore_errors=True)
    files = staged / "files"
    files.mkdir(parents=True, mode=0o700)
    _write_private(files / "ttywall.db", ins.db)
    for name, content in ins.keys.items():
        target = files / name
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_private(target, content)
    _write_private(staged / READY, b"1")


def discard_staged(data_dir: str | os.PathLike[str]) -> None:
    shutil.rmtree(Path(data_dir) / STAGED, ignore_errors=True)


def _targets(files: Path) -> list[str]:
    return [n for n in ("ttywall.db", *KEY_FILES) if (files / n).is_file()]


def _rollback(dd: Path, undo: Path, installed: list[str]) -> None:
    for name in installed:
        try:
            (dd / name).unlink()
        except OSError:
            pass
    if undo.is_dir():
        for p in sorted(undo.rglob("*")):
            if p.is_file():
                dest = dd / p.relative_to(undo)
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, dest)
        shutil.rmtree(undo, ignore_errors=True)


def apply_staged(data_dir: str | os.PathLike[str]) -> dict[str, Any] | None:
    """Swap a staged restore in. All or nothing: on any error the previous files are put back and the error
    raised. Must run while no process has the database open. Returns what was replaced, None when nothing was staged."""
    dd = Path(data_dir)
    staged, undo = dd / STAGED, dd / UNDO
    if undo.is_dir():  # an earlier swap died half way: first put the previous state back
        _rollback(dd, undo, [])
    if not staged.is_dir():
        return None
    if not (staged / READY).is_file():  # staging was interrupted: it was never complete
        shutil.rmtree(staged, ignore_errors=True)
        return None
    files = staged / "files"
    names = _targets(files)
    if "ttywall.db" not in names:
        shutil.rmtree(staged, ignore_errors=True)
        return None
    replaced = list(names) + ["ttywall.db-wal", "ttywall.db-shm"]
    installed: list[str] = []
    try:
        for name in replaced:  # the old files go to the undo directory (same file system: renames)
            src = dd / name
            if src.exists():
                (undo / name).parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, undo / name)
        for name in names:
            dest = dd / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".new")
            shutil.copyfile(files / name, tmp)
            os.chmod(tmp, 0o644 if name.endswith(".crt") else 0o600)
            os.replace(tmp, dest)
            installed.append(name)
    except BaseException:
        _rollback(dd, undo, installed)
        raise
    kept = [n for n in KEY_FILES if (undo / n).is_file()]
    if kept:  # the keys we replaced stay readable for the operator, outside the data files
        kd = backups_dir(dd) / f"pre-restore-keys-{_stamp()}"
        kd.mkdir(mode=0o700, exist_ok=True)
        for n in kept:
            (kd / n).parent.mkdir(parents=True, exist_ok=True)
            os.replace(undo / n, kd / n)
    shutil.rmtree(undo, ignore_errors=True)
    shutil.rmtree(staged, ignore_errors=True)
    return {"database": True, "keys": [n for n in names if n != "ttywall.db"]}


def key_note(ins: Inspected, current_key_id: str | None, env_key: bool) -> str | None:
    """What the operator must know about the master key after a restore (None: nothing to add)."""
    if "secret.key" in ins.keys:
        if env_key:
            return ("the backup's master key was restored to the data directory, but TTYWALL_SECRET_KEY(_FILE) "
                    "overrides it: stored secrets need that variable to hold the backup's key, or re-entry")
        return None
    kid = ins.manifest.get("key_id")
    if kid and kid != current_key_id:  # current_key_id None: no key here yet, a new one will be generated
        return ("the backup was made under a different master key and does not contain it: stored source "
                "secrets will say 'needs re-entry' unless that key is supplied (TTYWALL_SECRET_KEY)")
    return None


def database_in_use(path: str | os.PathLike[str]) -> bool:
    """Has another process (a running server) the database open? In WAL mode every open connection holds a
    shared lock, so an exclusive lock is refused while one exists. Nothing is written."""
    if not os.path.isfile(path):
        return False
    try:
        c = sqlite3.connect(os.fspath(path), timeout=0, isolation_level=None)
    except sqlite3.Error:
        return False
    try:
        c.execute("PRAGMA locking_mode=EXCLUSIVE")
        c.execute("BEGIN EXCLUSIVE")
        c.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError as e:
        return "locked" in str(e) or "busy" in str(e)
    except sqlite3.Error:
        return False  # a damaged file: the restore replaces it (a raw copy is kept)
    finally:
        c.close()


def restore_inspected(data_dir: str | os.PathLike[str], ins: Inspected, *, current_key_id: str | None = None,
                      env_key: bool = False) -> dict[str, Any]:
    """Restore an archive that ``inspect`` accepted, with the server stopped: safety backup, stage, swap.
    A failure before the swap changes nothing; a failure during it is rolled back."""
    dd = Path(data_dir)
    safety = None
    cur = dd / "ttywall.db"
    if database_in_use(cur):
        raise BackupError("in_use", "the database is open in another process: stop the ttywall server first "
                                    "(or restore in the web interface)")
    if cur.is_file():
        try:
            safety = create_backup(from_file(cur), dd, kind="prerestore").name
        except (sqlite3.Error, OSError):  # unreadable current database: keep the raw file instead
            raw = backups_dir(dd) / f"damaged-ttywall.db-{_stamp()}"
            shutil.copyfile(cur, raw)
            os.chmod(raw, 0o600)
            safety = raw.name
    stage_restore(dd, ins)
    try:
        apply_staged(dd)
    except BaseException:
        shutil.rmtree(dd / STAGED, ignore_errors=True)
        raise
    out = ins.summary()
    out["safety_backup"] = safety
    out["key_note"] = key_note(ins, current_key_id, env_key)
    return out


def restore_offline(data_dir: str | os.PathLike[str], archive: bytes, passphrase: str | None = None, **kw: Any) -> dict[str, Any]:
    return restore_inspected(data_dir, inspect(archive, passphrase), **kw)
