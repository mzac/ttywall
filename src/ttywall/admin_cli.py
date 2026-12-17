"""``ttywall users add|list|reset-password``, ``ttywall tokens create|list|revoke`` and ``ttywall secrets rekey``: operator commands that work on the
settings database directly (like ``ttywall config``). Passwords and keys come from a prompt, stdin,
``--from-env`` or ``--from-file``, never from argv, and are never printed."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from typing import Sequence

from ttywall.config import ConfigError
from ttywall.settings.db import StoreUnusable
from ttywall.settings.process import ProcessSettings, resolve_data_dir
from ttywall.settings.secrets import KEY_FILE, MasterKeyError, NeedsReentry, SecretBox, new_key_text
from ttywall.settings.store import SettingsStore


def _value(args: argparse.Namespace, prompt: str, *, confirm: bool = False) -> str:
    if args.from_env:
        v = os.environ.get(args.from_env)
        if v is None:
            raise ConfigError(f"environment variable {args.from_env!r} is not set")
        return v
    if args.from_file:
        try:
            return Path(args.from_file).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as e:
            raise ConfigError(f"cannot read {args.from_file!r}: {e.strerror}") from None
    if sys.stdin.isatty():
        v = getpass.getpass(prompt)
        if confirm and getpass.getpass("again: ") != v:
            raise ConfigError("the two entries differ")
        return v
    return sys.stdin.read().rstrip("\r\n")


def _source(p: argparse.ArgumentParser) -> None:
    p.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    p.add_argument("--from-env", metavar="VAR", help="read the value from this environment variable")
    p.add_argument("--from-file", metavar="FILE", help="read the value from this file")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttywall")
    sub = p.add_subparsers(dest="area", required=True)
    u = sub.add_parser("users", help="local users").add_subparsers(dest="cmd", required=True)
    r = u.add_parser("reset-password", help="set a new password for a user (locked out, forgotten); "
                                            "the value comes from a prompt, stdin, --from-env or --from-file")
    r.add_argument("name")
    _source(r)
    r.add_argument("--force-change", action="store_true", help="the user must choose another password at sign-in")
    r.add_argument("--enable", action="store_true", help="also enable the account if it is disabled")
    a = u.add_parser("add", help="create a local user; the password comes from a prompt, stdin, "
                                 "--from-env or --from-file")
    a.add_argument("name")
    a.add_argument("--role", choices=("admin", "viewer"), default="viewer")
    _source(a)
    a.add_argument("--force-change", action="store_true", help="the user must choose another password at sign-in")
    ls = u.add_parser("list", help="list local users (never passwords)")
    ls.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    t = sub.add_parser("tokens", help="API tokens (Authorization: Bearer)").add_subparsers(dest="cmd", required=True)
    c = t.add_parser("create", help="create a token; it is printed once")
    c.add_argument("name")
    c.add_argument("--scope", choices=("read", "control", "admin"), default="read")
    c.add_argument("--expires-days", type=float, default=None, metavar="N", help="default: never expires")
    c.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    tl = t.add_parser("list", help="list tokens (never the secret)")
    tl.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    tr = t.add_parser("revoke", help="delete a token by id (see list) or name")
    tr.add_argument("token", help="the numeric id, or the exact name")
    tr.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    s = sub.add_parser("secrets", help="encrypted secrets").add_subparsers(dest="cmd", required=True)
    k = s.add_parser("rekey", help="re-encrypt every stored secret under a new master key")
    _source(k)
    k.add_argument("--generate", action="store_true",
                   help="make a new random key and write it to the key file (never printed)")
    k.add_argument("--drop-undecryptable", action="store_true",
                   help="delete stored secrets the current key cannot decrypt (they need re-entry anyway)")
    return p


def _key_file(dd: str) -> Path | None:
    """Where the current master key lives, when it is a file this command may replace."""
    f = os.environ.get("TTYWALL_SECRET_KEY_FILE")
    if os.environ.get("TTYWALL_SECRET_KEY"):
        return None
    return Path(f) if f else Path(dd) / KEY_FILE


def reset_password(args: argparse.Namespace, st: SettingsStore) -> int:
    from ttywall.web import passwords
    from ttywall.web.auth import PENDING_KEY

    row = st.db.one("SELECT id, disabled FROM users WHERE name=?", (args.name,))
    if row is None:
        print(f"ttywall users: no such user {args.name!r}", file=sys.stderr)
        return 1
    pw = _value(args, f"new password for {args.name}: ", confirm=True)
    if not (passwords.MIN_LENGTH <= len(pw) <= passwords.MAX_LENGTH):
        print(f"ttywall users: the password needs at least {passwords.MIN_LENGTH} characters", file=sys.stderr)
        return 2
    if pw == "admin":
        print("ttywall users: choose a different password", file=sys.stderr)
        return 2
    h = passwords.hash_password(pw)
    with st.db.transaction():
        st.db.execute("UPDATE users SET password_hash=?, must_change=? WHERE id=?",
                      (h, 1 if args.force_change else 0, row["id"]))
        if args.enable:
            st.db.execute("UPDATE users SET disabled=0 WHERE id=?", (row["id"],))
        st.db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
        pend = st.meta(PENDING_KEY)
        if pend and int(pend) == row["id"]:
            st.db.execute("DELETE FROM meta WHERE key=?", (PENDING_KEY,))
        st.audit("cli", "password_reset", args.name)
    note = " The account is still disabled (use --enable)." if row["disabled"] and not args.enable else ""
    print(f"password of {args.name!r} changed; its sessions ended.{note}")
    return 0


def add_user(args: argparse.Namespace, st: SettingsStore) -> int:
    import sqlite3
    import time

    from ttywall.web import passwords
    from ttywall.web.api_write import USER_RE

    if not USER_RE.match(args.name):
        print("ttywall users: name: 1-64 letters, digits and . _ @ -", file=sys.stderr)
        return 2
    if st.db.one("SELECT 1 FROM users WHERE name=?", (args.name,)) is not None:
        print(f"ttywall users: a user named {args.name!r} exists (use reset-password)", file=sys.stderr)
        return 1
    pw = _value(args, f"password for {args.name}: ", confirm=True)
    if not (passwords.MIN_LENGTH <= len(pw) <= passwords.MAX_LENGTH):
        print(f"ttywall users: the password needs at least {passwords.MIN_LENGTH} characters", file=sys.stderr)
        return 2
    if pw == "admin":
        print("ttywall users: choose a different password", file=sys.stderr)
        return 2
    h = passwords.hash_password(pw)
    try:
        with st.db.transaction():
            st.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) VALUES (?,?,?,?,?)",
                          (args.name, h, args.role, 1 if args.force_change else 0, time.time()))
            st.audit("cli", "user_created", args.name)
    except sqlite3.IntegrityError:
        print(f"ttywall users: a user named {args.name!r} exists", file=sys.stderr)
        return 1
    print(f"user {args.name!r} created with role {args.role}.")
    return 0


def list_users(st: SettingsStore) -> int:
    rows = st.db.query("SELECT name, role, disabled, must_change FROM users ORDER BY name")
    for r in rows:
        flags = [f for f, on in (("disabled", r["disabled"]), ("must-change", r["must_change"])) if on]
        print(f"{r['name']}\t{r['role']}\t{','.join(flags) or '-'}")
    return 0


def tokens_cmd(args: argparse.Namespace, st: SettingsStore) -> int:
    import hashlib
    import secrets as _secrets
    import time

    db = st.db
    if args.cmd == "list":
        for r in db.query("SELECT id, name, scope, created, last_used, expires FROM api_tokens ORDER BY id"):
            fmt = lambda v: time.strftime("%Y-%m-%d %H:%M", time.gmtime(v)) if v else "-"  # noqa: E731
            print(f"ttwa_{r['id']}_\t{r['name']}\t{r['scope']}\tcreated {fmt(r['created'])}\t"
                  f"last used {fmt(r['last_used'])}\texpires {fmt(r['expires']) if r['expires'] else 'never'}")
        return 0
    if args.cmd == "revoke":
        rows = (db.query("SELECT id, name FROM api_tokens WHERE id=?", (int(args.token),)) if args.token.isdigit()
                else db.query("SELECT id, name FROM api_tokens WHERE name=?", (args.token,)))
        if len(rows) != 1:
            print(f"ttywall tokens: {'no' if not rows else 'several'} token matches {args.token!r}", file=sys.stderr)
            return 1
        with db.transaction():
            db.execute("DELETE FROM api_tokens WHERE id=?", (rows[0]["id"],))
            st.audit("cli", "token_revoked", f"ttwa_{rows[0]['id']}_ {rows[0]['name']}")
        print("revoked")
        return 0
    name = args.name.strip()
    if not 1 <= len(name) <= 64:
        print("ttywall tokens: the name is 1-64 characters", file=sys.stderr)
        return 2
    if args.expires_days is not None and not 0 < args.expires_days <= 3650:
        print("ttywall tokens: --expires-days is up to 3650", file=sys.stderr)
        return 2
    now = time.time()
    rnd = _secrets.token_urlsafe(32)
    sha = lambda x: hashlib.sha256(x.encode()).hexdigest()  # noqa: E731
    with db.transaction():
        cur = db.execute("INSERT INTO api_tokens (name, token_hash, scope, created, expires) VALUES (?,?,?,?,?)",
                         (name, sha("pending-" + rnd), args.scope, now,
                          now + args.expires_days * 86400 if args.expires_days else None))
        token = f"ttwa_{cur.lastrowid}_{rnd}"
        db.execute("UPDATE api_tokens SET token_hash=? WHERE id=?", (sha(token), cur.lastrowid))
        st.audit("cli", "token_created", f"ttwa_{cur.lastrowid}_ {name} ({args.scope})")
    print(token)
    return 0


def rekey(args: argparse.Namespace, st: SettingsStore, dd: str) -> int:
    kf = _key_file(dd)
    if args.generate:
        if kf is None:
            print("ttywall secrets: the current key comes from TTYWALL_SECRET_KEY; give the new key with "
                  "--from-env/--from-file/stdin (a generated key would have nowhere to go)", file=sys.stderr)
            return 2
        text = new_key_text()
    else:
        text = _value(args, "new master key (hex, base64 or passphrase): ")
    new_box = SecretBox.from_key_text(text, "file" if kf else "env")
    if new_box.key_id == st.box.key_id:
        print("ttywall secrets: that is the current key; nothing to do", file=sys.stderr)
        return 2
    staged = None
    if kf is not None:
        # stage the new key next to the old one BEFORE the database changes: a crash between the two steps
        # leaves both keys on disk, never secrets nobody can decrypt
        staged = kf.with_name(kf.name + ".new")
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text + "\n")
            f.flush()
            os.fsync(f.fileno())
    try:
        st.rekey(new_box, drop_undecryptable=args.drop_undecryptable, actor="cli")
    except NeedsReentry:
        if staged:
            staged.unlink(missing_ok=True)
        print("ttywall secrets: a stored secret cannot be decrypted with the current key; use "
              "--drop-undecryptable to delete such secrets (they need re-entry anyway)", file=sys.stderr)
        return 2
    except BaseException:
        if staged:
            staged.unlink(missing_ok=True)
        raise
    n = len(st.secret_info())
    if staged is not None and kf is not None:
        os.replace(staged, kf)
        print(f"{n} secret(s) re-encrypted; the new key is in {kf} (mode 0600). Restart the server.")
    else:
        print(f"{n} secret(s) re-encrypted. Set TTYWALL_SECRET_KEY / TTYWALL_SECRET_KEY_FILE to the NEW key "
              "before the next start, otherwise they need re-entry.")
    return 0


def main(argv: Sequence[str]) -> int:
    args = build_parser().parse_args(list(argv))
    try:
        dd = resolve_data_dir({}, flag=args.data_dir)
        if dd is None:
            raise ConfigError("no data directory: set --data-dir or TTYWALL_DATA_DIR")
        st = SettingsStore.open(ProcessSettings(data_dir=dd))
    except (StoreUnusable, MasterKeyError, ConfigError) as e:
        print(f"ttywall {args.area}: {e}", file=sys.stderr)
        return 2
    try:
        if args.area == "users":
            if args.cmd == "add":
                return add_user(args, st)
            if args.cmd == "list":
                return list_users(st)
            return reset_password(args, st)
        if args.area == "tokens":
            return tokens_cmd(args, st)
        return rekey(args, st, dd)
    except (ConfigError, MasterKeyError) as e:
        print(f"ttywall {args.area}: {e}", file=sys.stderr)
        return 2
    finally:
        st.close()
