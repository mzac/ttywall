"""``ttywall backup create|list|restore``: operator commands that work on the data directory directly.

``create`` may run while the server runs (SQLite online backup). ``restore`` needs the server STOPPED: it
replaces the database (and, when the archive carries them, the key files). Passphrases come from a prompt,
``--passphrase-env VAR`` or ``--passphrase-file FILE``, never from argv, and are never printed.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from pathlib import Path
from typing import Sequence

from ttywall.config import ConfigError
from ttywall.settings import backup
from ttywall.settings.backup import BackupError
from ttywall.settings.db import StoreUnusable
from ttywall.settings.process import ProcessSettings, resolve_data_dir
from ttywall.settings.secrets import MasterKeyError, SecretBox


def _pass_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--passphrase-env", metavar="VAR", help="read the passphrase from this environment variable")
    p.add_argument("--passphrase-file", metavar="FILE", help="read the passphrase from this file")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttywall backup")
    p.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="write a backup into <data dir>/backups (or --output)")
    c.add_argument("--output", "-o", metavar="FILE", help="write the archive here instead")
    c.add_argument("--with-keys", action="store_true",
                   help="also wrap the master key and TLS/SSH keys with a passphrase (prompted, or given as below)")
    _pass_args(c)
    sub.add_parser("list", help="list the backups in <data dir>/backups")
    r = sub.add_parser("restore", help="restore a backup (the server must be stopped)")
    r.add_argument("file")
    r.add_argument("--check", action="store_true", help="only check the archive, change nothing")
    _pass_args(r)
    return p


def _passphrase(args: argparse.Namespace, *, confirm: bool, required: bool) -> str | None:
    if args.passphrase_env:
        v = os.environ.get(args.passphrase_env)
        if v is None:
            raise ConfigError(f"environment variable {args.passphrase_env!r} is not set")
        return v
    if args.passphrase_file:
        try:
            return Path(args.passphrase_file).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as e:
            raise ConfigError(f"cannot read {args.passphrase_file!r}: {e.strerror}") from None
    if not required:
        return None
    if sys.stdin.isatty():
        v = getpass.getpass("passphrase: ")
        if confirm and getpass.getpass("again: ") != v:
            raise ConfigError("the two entries differ")
        return v
    return sys.stdin.read().rstrip("\r\n")


def _env_key() -> bool:
    return bool(os.environ.get("TTYWALL_SECRET_KEY") or os.environ.get("TTYWALL_SECRET_KEY_FILE"))


def _have_key(dd: str) -> bool:
    return _env_key() or os.path.isfile(os.path.join(dd, "secret.key"))


def _fmt(b: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(b["mtime"]))
    return f"{b['name']}  {b['kind']:<12} {b['size']:>10} bytes  {when} UTC  schema {b['schema']}" \
           f"{'  keys' if b['keys'] else ''}{'' if b['readable'] else '  UNREADABLE'}"


def main(argv: Sequence[str]) -> int:
    args = build_parser().parse_args(list(argv))
    try:
        dd = resolve_data_dir({}, flag=args.data_dir)
        if dd is None:
            raise ConfigError("no data directory: set --data-dir or TTYWALL_DATA_DIR")
        if args.cmd == "list":
            items = backup.list_backups(dd)
            for b in items:
                print(_fmt(b))
            if not items:
                print("no backups")
            return 0
        if args.cmd == "restore":
            return _restore(args, dd)
        return _create(args, dd)
    except BackupError as e:
        print(f"ttywall backup: {e.message}", file=sys.stderr)
        return 1
    except (ConfigError, StoreUnusable, MasterKeyError, OSError) as e:
        print(f"ttywall backup: {e if not isinstance(e, OSError) else e.strerror}", file=sys.stderr)
        return 2


def _create(args: argparse.Namespace, dd: str) -> int:
    from ttywall.settings.store import DB_FILE

    if not os.path.isfile(os.path.join(dd, DB_FILE)):
        raise ConfigError(f"there is no database in {dd!r}")
    box = None
    pw = None
    if args.with_keys or args.passphrase_env or args.passphrase_file:
        pw = _passphrase(args, confirm=True, required=True)
        box = SecretBox.load(dd)
    elif _have_key(dd):  # only to name the key in the manifest (key_id); never generates one
        box = SecretBox.load(dd)
    src = backup.from_file(os.path.join(dd, DB_FILE))
    if args.output:
        data = backup.build_archive(src, kind="manual", data_dir=dd, passphrase=pw, box=box)
        backup._write_private(Path(args.output), data)
        print(f"{args.output}" + (" (keys wrapped with the passphrase)" if pw else ""))
    else:
        path = backup.create_backup(src, dd, kind="manual", passphrase=pw, box=box)
        print(f"{path}" + (" (keys wrapped with the passphrase)" if pw else ""))
    return 0


def _restore(args: argparse.Namespace, dd: str) -> int:
    try:
        data = Path(args.file).read_bytes()
    except OSError as e:
        raise ConfigError(f"cannot read {args.file!r}: {e.strerror}") from None
    pw = _passphrase(args, confirm=False, required=False)
    try:
        ins = backup.inspect(data, pw)
    except BackupError as e:
        if e.code != "needs_passphrase" or pw is not None or not sys.stdin.isatty():
            raise
        ins = backup.inspect(data, getpass.getpass("passphrase: "))
    s = ins.summary()
    print(f"backup of {s['created']}, ttywall {s['app_version']}, schema {s['schema']}, kind {s['kind']}, "
          f"keys: {', '.join(s['includes_keys']) or 'none'}")
    if args.check:
        print("the archive is intact; nothing was changed")
        return 0
    cur_id = None
    env_key = _env_key()
    if _have_key(dd):  # never generate a key here
        try:
            cur_id = SecretBox.load(dd).key_id
        except MasterKeyError:
            pass
    out = backup.restore_inspected(dd, ins, current_key_id=cur_id, env_key=env_key)
    print("restored." + (f" The previous state is in backups/{out['safety_backup']}" if out["safety_backup"] else ""))
    if out["key_note"]:
        print("note: " + out["key_note"])
    return 0
