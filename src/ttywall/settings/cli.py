"""``ttywall config``: get, set, delete, import, export, secret. Operates on the
settings database directly (the running server notices the new revision within
about two seconds). No secret value is ever printed."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

import yaml

from ttywall.core import yamlload

from ttywall.config import ConfigError
from ttywall.settings.refs import SourceInUse
from ttywall.settings.db import StoreUnusable
from ttywall.settings.process import ProcessSettings, resolve_data_dir
from ttywall.settings.secrets import MasterKeyError
from ttywall.settings.store import SECTIONS, LockedError, SettingsStore

KIND_ALIAS = {"plugins": "plugins", "pages": "pages", "displays": "display_configs",
              "display_configs": "display_configs", "dashboards": "dashboards", "themes": "themes",
              "schedules": "schedules", "webhooks": "webhooks"}


def _parse_path(path: str) -> tuple[str, str, str | None]:
    """-> ("section", name, None) | ("object", kind, id) | ("kind", kind, None)"""
    if path in SECTIONS:
        return "section", path, None
    kind, _, oid = path.partition("/")
    if kind in KIND_ALIAS:
        return ("object", KIND_ALIAS[kind], oid) if oid else ("kind", KIND_ALIAS[kind], None)
    raise ConfigError(f"unknown path {path!r}: use a section ({', '.join(SECTIONS)}) or "
                      "plugins/<id>, pages/<id>, displays/<id>, dashboards/<id>, themes/<id>, schedules/<id>, webhooks/<id>")


def _owner(path: str) -> tuple[str, str]:
    t, a, b = _parse_path(path)
    if t == "section":
        return "settings", a
    if t == "object":
        return a, b or ""
    raise ConfigError("give an object: plugins/<id> or a section such as mqtt")


def _load_value(text: str) -> Any:
    if text == "-":
        text = sys.stdin.read()
    elif text.startswith("@"):
        try:
            text = Path(text[1:]).read_text(encoding="utf-8")
        except OSError as e:
            raise ConfigError(f"cannot read {text[1:]!r}: {e.strerror}") from None
    try:
        return yamlload.load(text)  # JSON is YAML
    except yaml.YAMLError:
        raise ConfigError("the value is not valid YAML/JSON") from None


def _dump(doc: Any) -> str:
    return yaml.safe_dump(doc, sort_keys=False, default_flow_style=False).rstrip() + "\n"


def _read_secret(args: argparse.Namespace) -> str:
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
        return getpass.getpass("value (hidden): ")
    return sys.stdin.read().rstrip("\r\n")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttywall config", description="Read and change the settings database")
    p.add_argument("--data-dir", default=None, help="data directory (default $TTYWALL_DATA_DIR, else /data)")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get", help="list everything, or show one section/object")
    g.add_argument("path", nargs="?")
    s = sub.add_parser("set", help="create or replace a section or object (YAML/JSON, @file or - for stdin)")
    s.add_argument("path")
    s.add_argument("value")
    d = sub.add_parser("delete", help="delete a section or object")
    d.add_argument("path")
    d.add_argument("--force", action="store_true",
                   help="delete a source that pages, dashboards or alert settings still use (they are left dangling)")
    i = sub.add_parser("import", help="load a YAML file as ui objects (file-managed ones are skipped)")
    i.add_argument("file")
    i.add_argument("--replace", action="store_true", help="also delete ui objects the file does not declare")
    e = sub.add_parser("export", help="print everything as bootstrap YAML (secrets as *_file placeholders)")
    e.add_argument("--no-placeholders", action="store_true")
    sub.add_parser("history", help="the last configuration revisions")
    sec = sub.add_parser("secret", help="manage encrypted secrets (values are never printed)")
    ss = sec.add_subparsers(dest="scmd", required=True)
    sset = ss.add_parser("set", help="value from stdin (or --from-env / --from-file); never from argv")
    sset.add_argument("path", help="plugins/<id> or a section such as mqtt")
    sset.add_argument("name")
    sset.add_argument("--from-env")
    sset.add_argument("--from-file")
    sdel = ss.add_parser("delete")
    sdel.add_argument("path")
    sdel.add_argument("name")
    ss.add_parser("list", help="which secrets are set (and which need re-entry)")
    dsp = sub.add_parser("display", help="displays and their API keys (a running server notices within 2 s)")
    ds = dsp.add_subparsers(dest="dcmd", required=True)
    da = ds.add_parser("add", help="create a display and print its API key ONCE (for the installer's --key-file)")
    da.add_argument("name")
    ds.add_parser("list", help="the displays and whether they hold a key")
    dr = ds.add_parser("revoke", help="end the display's key (it returns to pairing)")
    dr.add_argument("name")
    dd = ds.add_parser("delete", help="remove the display")
    dd.add_argument("name")
    vk = sub.add_parser("viewer-key", help="SSH public keys allowed to use the optional pty viewer")
    vs = vk.add_subparsers(dest="vcmd", required=True)
    va = vs.add_parser("add", help="public key from a file, or - for stdin")
    va.add_argument("name")
    va.add_argument("file")
    va.add_argument("--keyboard", choices=("off", "navigate", "operate"), default="off",
                    help="what the key may do: off = view only (default), navigate = change page, operate = also acknowledge")
    vm = vs.add_parser("set-keyboard", help="change the keyboard mode of a viewer key")
    vm.add_argument("name")
    vm.add_argument("mode", choices=("off", "navigate", "operate"))
    vs.add_parser("list")
    vd = vs.add_parser("delete")
    vd.add_argument("name")
    return p


def _display_cmd(args: argparse.Namespace, st: SettingsStore, out) -> int:
    from ttywall.transport.pairing import DisplayService
    from ttywall.web.auth import ApiError

    svc = DisplayService(st)
    try:
        if args.dcmd == "list":
            for r in svc.list():
                out.write(f"{r.id}\t{'key ' + r.key_id if r.key_id else 'no key'}\t"
                          f"{'enabled' if r.enabled else 'disabled'}\n")
            return 0
        if args.dcmd == "add":
            _row, key = svc.create(args.name, actor="cli")
            out.write(key + "\n")  # the only time it is shown
            return 0
        row = next((r for r in svc.list() if r.name.lower() == args.name.lower() or r.id == args.name), None)
        if row is None:
            raise KeyError(args.name)
        if args.dcmd == "revoke":
            svc.revoke(row.id, actor="cli")
        else:
            svc.delete(row.id, actor="cli")
        out.write("ok\n")
        return 0
    except ApiError as e:
        raise ConfigError(e.message) from None


def _viewer_key_cmd(args: argparse.Namespace, st: SettingsStore, out) -> int:
    db = st.db
    if args.vcmd == "list":
        for r in db.query("SELECT name, public_key, keyboard FROM viewer_keys ORDER BY id"):
            out.write(f"{r['name']}\t{r['keyboard']}\t{' '.join(r['public_key'].split()[:2])[:60]}...\n")
        return 0
    if args.vcmd == "set-keyboard":
        if db.execute("UPDATE viewer_keys SET keyboard=? WHERE name=?", (args.mode, args.name)).rowcount == 0:
            raise KeyError(args.name)
        out.write("ok\n")
        return 0
    if args.vcmd == "delete":
        if db.execute("DELETE FROM viewer_keys WHERE name=?", (args.name,)).rowcount == 0:
            raise KeyError(args.name)
        out.write("ok\n")
        return 0
    import re
    import time

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", args.name):
        raise ConfigError("the name is 1-40 letters, digits, '.', '_' or '-'")
    text = _load_value_raw(args.file).strip()
    from ttywall.transport.sshd import key_fingerprint

    try:
        key_fingerprint(text)
    except Exception:  # noqa: BLE001
        raise ConfigError("that is not an SSH public key (one line: 'ssh-ed25519 AAAA... comment')") from None
    try:
        db.execute("INSERT INTO viewer_keys (name, public_key, created, keyboard) VALUES (?,?,?,?)",
                   (args.name, text, time.time(), args.keyboard))
    except sqlite3.IntegrityError:
        raise ConfigError(f"a viewer key called {args.name!r} exists") from None
    out.write("ok\n")
    return 0


def _load_value_raw(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read {path!r}: {e.strerror}") from None


def run(args: argparse.Namespace, st: SettingsStore, out) -> int:
    actor = "cli"
    if args.cmd == "display":
        return _display_cmd(args, st, out)
    if args.cmd == "viewer-key":
        return _viewer_key_cmd(args, st, out)
    if args.cmd == "get":
        if args.path is None:
            for name, (_doc, origin) in st.sections().items():
                out.write(f"{name}\t{origin}{' (locked)' if origin == 'file' else ''}\n")
            for kind in ("plugins", "pages", "display_configs", "dashboards", "themes", "schedules", "webhooks"):
                for o in st.list_objects(kind):
                    k = "displays" if kind == "display_configs" else kind
                    out.write(f"{k}/{o.id}\t{o.origin}{' (locked)' if o.locked else ''}\n")
            return 0
        t, a, b = _parse_path(args.path)
        if t == "kind":
            for o in st.list_objects(a):
                out.write(f"{o.id}\t{o.origin}{' (locked)' if o.locked else ''}\n")
            return 0
        if t == "section":
            cur = st.get_section(a)
            if cur is None:
                raise ConfigError(f"{a} is not set")
            doc, origin = cur
            owner = ("settings", a)
        else:
            o = st.get_object(a, b or "")
            if o is None:
                raise ConfigError(f"{args.path} does not exist")
            doc, origin = o.doc, o.origin
            owner = (a, o.id)
        out.write(f"# origin: {origin}{' (locked: managed by the configuration file)' if origin == 'file' else ''}\n")
        for s in st.secret_info(*owner):
            out.write(f"# secret {s['name']}: {'needs re-entry' if s['needs_reentry'] else 'set'}\n")
        out.write(_dump(doc))
        return 0
    if args.cmd == "set":
        t, a, b = _parse_path(args.path)
        value = _load_value(args.value)
        if t == "section":
            st.set_section(a, value, actor=actor)
        elif t == "object":
            st.put_object(a, b or "", value, actor=actor)
        else:
            raise ConfigError("give an object path such as plugins/<id>")
        out.write(f"ok (revision {st.revision})\n")
        return 0
    if args.cmd == "delete":
        t, a, b = _parse_path(args.path)
        if t == "section":
            st.delete_section(a, actor=actor)
        elif t == "object":
            force = bool(getattr(args, "force", False))
            if a == "plugins" and force:
                from ttywall.settings.refs import source_refs

                for r in source_refs(st, b or ""):
                    out.write(f"warning: still referenced by {r['text']}\n")
            st.delete_object(a, b or "", actor=actor, force=force)
        else:
            raise ConfigError("give an object path such as plugins/<id>")
        out.write(f"ok (revision {st.revision})\n")
        return 0
    if args.cmd == "import":
        data = _load_value("@" + args.file)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ConfigError("the file must be a YAML mapping")
        rep = st.import_document(data, replace=args.replace, actor=actor)
        for label, items in (("added", rep.added), ("updated", rep.updated), ("removed", rep.removed),
                             ("skipped (managed by the configuration file)", rep.skipped)):
            for x in items:
                out.write(f"{label}: {x}\n")
        if not (rep.changed or rep.skipped):
            out.write("nothing to do\n")
        return 0
    if args.cmd == "export":
        out.write(_dump(st.export(placeholders=not args.no_placeholders)))
        return 0
    if args.cmd == "history":
        for h in st.history():
            out.write(f"{h['revision']}\t{h['actor']}\t{h['summary']}\n")
        return 0
    if args.cmd == "secret":
        if args.scmd == "list":
            for s in st.secret_info():
                out.write(f"{s['kind']}/{s['owner']}\t{s['name']}\t"
                          f"{'needs re-entry' if s['needs_reentry'] else 'set'}\n")
            return 0
        kind, owner = _owner(args.path)
        if args.scmd == "set":
            st.set_secret(kind, owner, args.name, _read_secret(args), actor=actor)
            doc = (st.get_section(owner) or (None,))[0] if kind == "settings" else \
                getattr(st.get_object(kind, owner), "doc", None)
            for ref in (f"{args.name}_file", f"{args.name}_env"):
                if isinstance(doc, dict) and ref in doc:
                    out.write(f"note: {args.path} also has {ref}, which takes precedence over the stored value\n")
        else:
            st.delete_secret(kind, owner, args.name, actor=actor)
        out.write(f"ok (revision {st.revision})\n")
        return 0
    return 2


def main(argv: Sequence[str], out=None) -> int:
    out = out or sys.stdout
    args = build_parser().parse_args(list(argv))
    try:
        dd = resolve_data_dir({}, flag=args.data_dir)
        if dd is None:
            raise ConfigError("no data directory: set --data-dir or TTYWALL_DATA_DIR")
        st = SettingsStore.open(ProcessSettings(data_dir=dd))
    except (StoreUnusable, MasterKeyError, ConfigError) as e:
        print(f"ttywall config: {e}", file=sys.stderr)
        return 2
    try:
        return run(args, st, out)
    except LockedError as e:
        print(f"ttywall config: locked: {e}", file=sys.stderr)
        return 3
    except KeyError as e:
        print(f"ttywall config: not found: {e.args[0]}", file=sys.stderr)
        return 1
    except SourceInUse as e:
        print(f"ttywall config: in use: {e}\nRemove those boxes and settings first, or repeat with --force "
              "(they are left pointing at a missing source).", file=sys.stderr)
        return 2
    except ConfigError as e:
        print(f"ttywall config: {e}", file=sys.stderr)
        return 2
    finally:
        st.close()
