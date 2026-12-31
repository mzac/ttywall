"""The settings store: configuration objects with origin ``file`` | ``ui``, encrypted
secrets, runtime state, revisions. Public API for the other milestones.

Objects are validated JSON documents in the bootstrap file's shape. An object whose
origin is ``file`` is locked: only ``import_bootstrap`` may change or delete it, and
the file always wins over a ``ui`` object of the same id (reported, not silent).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ttywall.config import Config, ConfigError, get_secret, validate_dict
from ttywall.settings.refs import SourceInUse, source_refs
from ttywall.settings.rename import move_row, move_secrets
from ttywall.settings.db import Database
from ttywall.settings.process import ProcessSettings
from ttywall.settings.secrets import MasterKeyError, NeedsReentry, SecretBox

log = logging.getLogger(__name__)

HISTORY_KEEP = 20
RENAMES_META = "renames"  # meta key: [[revision, kind, old, new], ...] of the revisions in the history (#230)
DB_FILE = "ttywall.db"

# bootstrap top-level key -> storage. Sections are one JSON row each.
SECTIONS = ("general", "problems", "mqtt", "rules", "walls")
# kind -> table. 'plugins' is a list in the file, the others are mappings id -> doc.
OBJECT_KINDS = ("plugins", "pages", "display_configs", "dashboards", "themes", "schedules", "webhooks")
FILE_KEY = {"plugins": "plugins", "pages": "pages", "display_configs": "displays", "dashboards": "dashboards",
            "themes": "themes", "schedules": "schedules", "webhooks": "webhooks"}


class _DryRun(Exception):
    """Rolls a dry-run import back."""


def _yaml_dump(doc: Any) -> str:
    import yaml

    return yaml.safe_dump(doc, sort_keys=True, default_flow_style=False)


class LockedError(Exception):
    """The object is managed by the configuration file and cannot be changed here."""


def _dumps(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, default=str, separators=(",", ":"))


def _norm(doc: Any) -> Any:
    """The document as it will read back from the database (YAML dates, int keys,
    tuples become JSON types), so comparisons do not see phantom changes."""
    return json.loads(_dumps(doc))


def _swap_key_page(b: Any, old: str, new: str) -> Any:
    if b == old:
        return new
    if isinstance(b, dict) and b.get("page") == old:
        return {**b, "page": new}
    return b


@dataclass
class ObjectRow:
    kind: str
    id: str
    doc: Any
    origin: str
    enabled: bool = True
    position: int = 0

    @property
    def locked(self) -> bool:
        return self.origin == "file"


@dataclass
class ImportReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    overridden: list[str] = field(default_factory=list)  # a ui object the file took over (file wins)
    skipped: list[str] = field(default_factory=list)  # (non-file import) locked objects left alone
    diff: str = ""  # dry run: unified diff of the exported configuration, before -> after
    renamed: list[tuple[str, str, str]] = field(default_factory=list)  # revert: (kind, name now, name restored)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed or self.overridden)


class SettingsStore:
    def __init__(self, db: Database, box: SecretBox, process: ProcessSettings | None = None) -> None:
        self.db = db
        self.box = box
        self.process = process or ProcessSettings()
        self._listeners: list[Callable[[int], None]] = []
        # plugin type -> names of its secret options; the server sets its full
        # registry (``use_plugin_registry``), otherwise built-ins + entry points.
        self._plugin_registry: Any = None
        self._disabled_in_doc: set[str] = set()  # plugin ids marked ``enabled: false`` by the last parsed document

    # ---- open / close --------------------------------------------------------------

    @classmethod
    def open(cls, process: ProcessSettings | None = None, env: Mapping[str, str] | None = None) -> "SettingsStore":
        """Open (and migrate) ``<data_dir>/ttywall.db``; no data dir = in-memory.
        Raises ``SchemaTooNew`` / ``MasterKeyError`` with printable messages."""
        process = process or ProcessSettings()
        dd = process.data_dir
        if dd is None:
            log.warning("no data directory: settings are kept in memory only (set TTYWALL_DATA_DIR)")
        box = SecretBox.load(dd, env)
        db = Database(os.path.join(dd, DB_FILE) if dd else None)
        st = cls(db, box, process)
        st._init_meta()
        return st

    def close(self) -> None:
        self.db.close()

    def _init_meta(self) -> None:
        with self.db.transaction() as c:
            c.execute("INSERT OR IGNORE INTO meta VALUES ('instance_id', ?)", (os.urandom(8).hex(),))
            c.execute("INSERT OR IGNORE INTO meta VALUES ('created', ?)", (str(time.time()),))
            c.execute("INSERT OR IGNORE INTO meta VALUES ('config_revision', '0')")

    def meta(self, key: str) -> str | None:
        r = self.db.one("SELECT value FROM meta WHERE key=?", (key,))
        return r["value"] if r else None

    mqtt_auto: dict[str, Any] | None = None  # broker from the Home Assistant Supervisor; memory only (5.4)

    def _set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))

    @property
    def revision(self) -> int:
        """Configuration revision; another process (the CLI) bumping it is how a
        running server notices a change."""
        return int(self.meta("config_revision") or 0)

    @property
    def displays_revision(self) -> int:
        """Bumped by every change of the paired-displays table (which has no configuration history)."""
        return int(self.meta("displays_revision") or 0)

    def on_change(self, cb: Callable[[int], None]) -> None:
        """``cb(revision)`` after every committed configuration change made through
        this store object (not by another process: compare ``revision`` for that).
        Called synchronously in the writer's thread: an asyncio user must hop back
        with ``loop.call_soon_threadsafe`` if it writes from a worker thread."""
        self._listeners.append(cb)

    def use_plugin_registry(self, registry: Any) -> None:
        self._plugin_registry = registry

    def plugin_class(self, type_name: str) -> Any:
        """The plugin class of a type name, or None when the type is unknown here."""
        reg = self._plugin_registry
        if reg is None:
            from ttywall.plugins.base import PluginRegistry

            reg = PluginRegistry()
            reg.load_builtins()
            reg.load_entry_points()
            self._plugin_registry = reg
        try:
            return reg.get(type_name)
        except KeyError:
            return None

    def plugin_secret_names(self, type_name: str) -> list[str]:
        """Secret option names of a plugin type ([] when the type is unknown)."""
        cls = self.plugin_class(type_name)
        return list(cls.secrets) if cls is not None else []

    def _committed(self, summary: str, actor: str) -> int:
        """Inside the transaction: bump the revision and record history."""
        rev = self.revision + 1
        self._set_meta("config_revision", str(rev))
        self.db.execute(
            "INSERT INTO history (revision, at, actor, summary, snapshot) VALUES (?,?,?,?,?)",
            (rev, time.time(), actor, summary[:500], _dumps(self.export(placeholders=False))),
        )
        self.db.execute("DELETE FROM history WHERE revision <= ?", (rev - HISTORY_KEEP,))
        return rev

    def _notify(self, rev: int) -> None:
        for cb in list(self._listeners):
            try:
                cb(rev)
            except Exception:  # noqa: BLE001
                log.exception("settings change listener failed")

    def history(self, limit: int = HISTORY_KEEP) -> list[dict[str, Any]]:
        return [{"revision": r["revision"], "at": r["at"], "actor": r["actor"], "summary": r["summary"]}
                for r in self.db.query("SELECT revision, at, actor, summary FROM history "
                                       "ORDER BY revision DESC LIMIT ?", (limit,))]

    def _check(self) -> None:
        """Consistency check of the whole configuration (raises ConfigError)."""
        from ttywall.settings.snapshot import build_snapshot

        build_snapshot(self)

    # ---- sections ------------------------------------------------------------------

    def get_section(self, name: str) -> tuple[Any, str] | None:
        r = self.db.one("SELECT json, origin FROM settings WHERE section=?", (name,))
        return (json.loads(r["json"]), r["origin"]) if r else None

    def sections(self) -> dict[str, tuple[Any, str]]:
        return {r["section"]: (json.loads(r["json"]), r["origin"])
                for r in self.db.query("SELECT section, json, origin FROM settings ORDER BY section")}

    @staticmethod
    def validate_section(name: str, doc: Any) -> None:
        if name not in SECTIONS:
            raise ConfigError(f"unknown settings section {name!r} (known: {', '.join(SECTIONS)})")
        validate_dict({name: doc})

    def _put_section(self, name: str, doc: Any, origin: str) -> None:
        self.db.execute(
            "INSERT INTO settings (section, json, origin, revision, updated) VALUES (?,?,?,1,?) "
            "ON CONFLICT(section) DO UPDATE SET json=excluded.json, origin=excluded.origin, "
            "revision=revision+1, updated=excluded.updated", (name, _dumps(doc), origin, time.time()))

    def set_section(self, name: str, doc: Any, *, actor: str = "system") -> int:
        self.validate_section(name, doc)
        doc = _norm(doc)
        with self.db.transaction():
            cur = self.get_section(name)
            if cur and cur[1] == "file":
                raise LockedError(f"section {name!r} is managed by the configuration file")
            self._put_section(name, doc, "ui")
            self._check()
            rev = self._committed(f"set {name}", actor)
        self._notify(rev)
        return rev

    def delete_section(self, name: str, *, actor: str = "system") -> int:
        with self.db.transaction():
            cur = self.get_section(name)
            if cur is None:
                raise KeyError(name)
            if cur[1] == "file":
                raise LockedError(f"section {name!r} is managed by the configuration file")
            self.db.execute("DELETE FROM settings WHERE section=?", (name,))
            self.db.execute("DELETE FROM secrets WHERE kind='settings' AND owner=?", (name,))
            self._check()
            rev = self._committed(f"delete {name}", actor)
        self._notify(rev)
        return rev

    # ---- objects -------------------------------------------------------------------

    @staticmethod
    def _table(kind: str) -> str:
        if kind not in OBJECT_KINDS:
            raise ConfigError(f"unknown object kind {kind!r} (known: {', '.join(OBJECT_KINDS)})")
        return kind

    @staticmethod
    def validate_object(kind: str, oid: str, doc: Any) -> None:
        if kind == "plugins":
            if not isinstance(doc, Mapping) or doc.get("id") != oid:
                raise ConfigError("a plugin document must contain an 'id' equal to its id")
            try:
                validate_dict({"plugins": [doc]})
            except ConfigError as e:  # the path names the source by its id, as the snapshot check does
                raise ConfigError(str(e), path=("plugins", oid) + e.path[2:] if e.path else None) from None
        else:
            validate_dict({FILE_KEY[kind]: {oid: doc}})
            if kind == "themes":
                from ttywall.render.themes import BUILTIN, ThemeError, theme_from_doc

                if oid in BUILTIN:
                    raise ConfigError(f"themes/{oid}: the name belongs to a built-in theme")
                try:
                    theme_from_doc(oid, doc)
                except ThemeError as e:
                    raise ConfigError(f"themes/{oid}: {e}") from None

    def check_page_options(self, pages: Mapping[str, Any], plugins: Sequence[Mapping[str, Any]] = ()) -> None:
        """Raise ``ConfigError`` naming page, box, option and allowed values when a box option is wrong for its
        widget. Source instances come from the store, then ``plugins`` (what an import declares)."""
        from ttywall.core.pageoptions import format_error, option_errors, plugin_types_of

        types = plugin_types_of([o.doc for o in self.list_objects("plugins")])
        types.update(plugin_types_of(plugins))
        errs = option_errors(pages, types, self.process.plugin_dirs or ())
        if errs:
            page, n, opt, _msg = errs[0]
            raise ConfigError("; ".join(format_error(e, pages) for e in errs)[:600],
                              path=("pages", page, "boxes", n - 1) + (() if opt[:1] == ("appearance",) else ("options",))
                              + tuple(opt))

    def list_objects(self, kind: str, *, only_enabled: bool = False) -> list[ObjectRow]:
        t = self._table(kind)
        rows = self.db.query(f"SELECT id, json, origin, enabled, position FROM {t} "
                             + ("WHERE enabled=1 " if only_enabled else "") + "ORDER BY position, id")
        return [ObjectRow(kind, r["id"], json.loads(r["json"]), r["origin"], bool(r["enabled"]), r["position"])
                for r in rows]

    def get_object(self, kind: str, oid: str) -> ObjectRow | None:
        t = self._table(kind)
        r = self.db.one(f"SELECT id, json, origin, enabled, position FROM {t} WHERE id=?", (oid,))
        return ObjectRow(kind, r["id"], json.loads(r["json"]), r["origin"], bool(r["enabled"]), r["position"]) if r else None

    def _next_position(self, t: str) -> int:
        r = self.db.one(f"SELECT COALESCE(MAX(position), -1) + 1 AS p FROM {t}")
        return int(r["p"])

    def put_object(self, kind: str, oid: str, doc: Any, *, enabled: bool = True, actor: str = "system") -> int:
        """Create or replace a ``ui`` object. ``LockedError`` if the file manages it."""
        t = self._table(kind)
        self.validate_object(kind, oid, doc)
        if kind == "pages":
            self.check_page_options({oid: doc})
        doc = _norm(doc)
        with self.db.transaction():
            cur = self.get_object(kind, oid)
            if cur and cur.locked:
                raise LockedError(f"{kind}/{oid} is managed by the configuration file")
            pos = cur.position if cur else self._next_position(t)
            self.db.execute(
                f"INSERT INTO {t} (id, json, origin, enabled, position, updated) VALUES (?,?,'ui',?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET json=excluded.json, enabled=excluded.enabled, updated=excluded.updated",
                (oid, _dumps(doc), int(enabled), pos, time.time()))
            self._check()
            rev = self._committed(f"{'update' if cur else 'add'} {kind}/{oid}", actor)
        self._notify(rev)
        return rev

    def rename_page(self, old: str, new: str, *, actor: str = "system") -> list[str]:
        """Rename a ``ui`` page and every reference to it (dashboards: pages, rotate_pages, dwell; display
        assignments: pages; schedules: set.page; webhook rules: do.page), in one revision. Refused (``LockedError``) when the page or an
        object that names it is managed by the configuration file, ``KeyError`` when it does not exist,
        ``ConfigError`` when ``new`` is taken. Returns the references changed ("dashboards/main", ...)."""

        def swap(v: Any) -> Any:
            return new if v == old else v

        with self.db.transaction():
            cur = self.get_object("pages", old)
            if cur is None:
                raise KeyError(f"pages/{old}")
            if cur.locked:
                raise LockedError(f"pages/{old} is managed by the configuration file")
            if self.get_object("pages", new) is not None:
                raise ConfigError(f"a page named {new!r} exists already")
            self.validate_object("pages", new, cur.doc)
            changed: list[tuple[str, ObjectRow, Any]] = []
            was, now_ = f"page:{old}", f"page:{new}"  # the screensaver that shows the page (#905)

            def swap_saver(v: Any) -> Any:
                return now_ if v == was else v

            for kind in ("dashboards", "display_configs", "schedules", "webhooks"):
                for o in self.list_objects(kind):
                    if not isinstance(o.doc, dict):
                        continue
                    d = json.loads(json.dumps(o.doc))
                    if kind == "webhooks":  # rules that switch a display to the page (#525)
                        for r in d.get("rules") or ():
                            do = r.get("do") if isinstance(r, dict) else None
                            if isinstance(do, dict) and do.get("page") == old:
                                do["page"] = new
                    elif kind in ("dashboards", "display_configs"):
                        sv = d.get("screensaver")
                        if sv == was:
                            d["screensaver"] = now_
                        elif isinstance(sv, dict):
                            if sv.get("style") == was:
                                sv["style"] = now_
                            if isinstance(sv.get("playlist"), list):
                                sv["playlist"] = [swap_saver(x) for x in sv["playlist"]]
                        for key in ("pages", "rotate_pages"):
                            if isinstance(d.get(key), list):
                                d[key] = [swap(p) for p in d[key]]
                        if isinstance(d.get("dwell"), dict) and old in d["dwell"]:
                            d["dwell"] = {swap(k): v for k, v in d["dwell"].items()}
                        kb = d if kind == "dashboards" else d.get("keyboard")
                        if isinstance(kb, dict) and isinstance(kb.get("keys"), dict):  # custom keys (#155)
                            kb["keys"] = {k: _swap_key_page(b, old, new) for k, b in kb["keys"].items()}
                    else:
                        st = d.get("set")
                        if isinstance(st, dict) and st.get("page") == old:
                            st["page"] = new
                        if isinstance(st, dict) and st.get("screensaver") == was:
                            st["screensaver"] = now_
                    if d != o.doc:
                        if o.locked:
                            raise LockedError(f"{kind}/{o.id} names this page and is managed by the configuration file")
                        changed.append((kind, o, d))
            walls = self.get_section("walls")  # a wall with a fixed page (#134)
            wall_doc = json.loads(json.dumps(walls[0])) if walls and isinstance(walls[0], dict) else None
            wall_ids = [w for w, d in (wall_doc or {}).items() if isinstance(d, dict) and d.get("page") == old]
            if wall_ids:
                if walls[1] == "file":
                    raise LockedError("section 'walls' names this page and is managed by the configuration file")
                for w in wall_ids:
                    wall_doc[w]["page"] = new
            self.db.execute("UPDATE pages SET id=?, updated=? WHERE id=?", (new, time.time(), old))
            if wall_ids:
                self._put_section("walls", _norm(wall_doc), "ui")
            move_secrets(self, "pages", old, new)
            for kind, o, d in changed:
                self.db.execute(f"UPDATE {self._table(kind)} SET json=?, updated=? WHERE id=?",
                                (_dumps(_norm(d)), time.time(), o.id))
            self._check()
            rev = self._committed(f"rename pages/{old} to {new}", actor)
            self._record_renames(rev, [("pages", old, new)])
        self._notify(rev)
        return [f"{k}/{o.id}" for k, o, _ in changed] + [f"walls/{w}" for w in wall_ids]

    def delete_object(self, kind: str, oid: str, *, actor: str = "system", force: bool = False,
                      remove_boxes: bool = False) -> int:
        """Delete a ``ui`` object. A source that pages, dashboards or alert settings still use raises
        ``SourceInUse`` (409 in the web interface) unless ``force``. ``remove_boxes`` (sources) first takes the page
        boxes that name the source out of their pages, in the same transaction and revision (a page left without
        boxes stays); anything else that names the source (rules, alert overrides, graphics) still refuses, and then
        nothing changes. ``self.removed_boxes`` is set to how many boxes went (per call, under the lock)."""
        t = self._table(kind)
        self.removed_boxes = 0
        with self.db.transaction():
            cur = self.get_object(kind, oid)
            if cur is None:
                raise KeyError(f"{kind}/{oid}")
            if cur.locked:
                raise LockedError(f"{kind}/{oid} is managed by the configuration file")
            gone = 0
            if kind == "plugins" and remove_boxes:
                gone = self._strip_boxes(oid)
            if kind == "plugins" and not force:
                refs = source_refs(self, oid)
                if refs:
                    raise SourceInUse(oid, refs)
            self.db.execute(f"DELETE FROM {t} WHERE id=?", (oid,))
            self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=?", (kind, oid))
            self._check()
            rev = self._committed(f"delete {kind}/{oid}" + (f" and {gone} page box{'' if gone == 1 else 'es'} that used it"
                                                          if gone else ""), actor)
            self.removed_boxes = gone
        self._notify(rev)
        return rev

    def delete_pages(self, ids: list[str], keep: Callable[[str], str | None], *, actor: str = "system") -> tuple[list[str], dict[str, str]]:
        """Delete several ``ui`` pages as ONE change (one revision, so one revert brings them all back). ``keep(id)`` is
        asked inside the transaction and returns a reason to leave a page alone (None = delete it); a page that does
        not exist or is managed by the configuration file is left alone too. Returns ``(deleted, {left alone: reason})``."""
        deleted: list[str] = []
        left: dict[str, str] = {}
        with self.db.transaction():
            for oid in dict.fromkeys(ids):
                cur = self.get_object("pages", oid)
                why = ("no such page" if cur is None else "managed by the configuration file" if cur.locked else keep(oid))
                if why:
                    left[oid] = why
                    continue
                self.db.execute("DELETE FROM pages WHERE id=?", (oid,))
                self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=?", ("pages", oid))
                deleted.append(oid)
            if not deleted:
                return deleted, left
            self._check()
            rev = self._committed(f"delete {len(deleted)} page{'' if len(deleted) == 1 else 's'}: " + ", ".join(deleted), actor)
        self._notify(rev)
        return deleted, left

    def _strip_boxes(self, sid: str) -> int:
        """Inside a transaction: remove the page boxes that name source ``sid``. ``LockedError`` when such a page is
        managed by the configuration file. Returns how many boxes went."""
        from ttywall.settings.refs import box_sources

        gone = 0
        for row in self.list_objects("pages"):
            doc = row.doc if isinstance(row.doc, dict) else {}
            boxes = doc.get("boxes") or []
            keep = [b for b in boxes if sid not in box_sources(b)]
            if len(keep) == len(boxes):
                continue
            if row.locked:
                raise LockedError(f"pages/{row.id} uses this source and is managed by the configuration file")
            self.db.execute("UPDATE pages SET json=?, updated=? WHERE id=?",
                            (_dumps(_norm(dict(doc, boxes=keep))), time.time(), row.id))
            gone += len(boxes) - len(keep)
        return gone

    def set_enabled(self, kind: str, oid: str, enabled: bool, *, actor: str = "system") -> int:
        """Enable or disable a ``ui`` object (a disabled source is kept but not run)."""
        t = self._table(kind)
        with self.db.transaction():
            cur = self.get_object(kind, oid)
            if cur is None:
                raise KeyError(f"{kind}/{oid}")
            if cur.locked:
                raise LockedError(f"{kind}/{oid} is managed by the configuration file")
            self.db.execute(f"UPDATE {t} SET enabled=?, updated=? WHERE id=?", (int(enabled), time.time(), oid))
            self._check()
            rev = self._committed(f"{'enable' if enabled else 'disable'} {kind}/{oid}", actor)
        self._notify(rev)
        return rev

    def history_snapshot(self, revision: int) -> dict[str, Any] | None:
        r = self.db.one("SELECT snapshot FROM history WHERE revision=?", (revision,))
        return json.loads(r["snapshot"]) if r else None

    def revert(self, revision: int, *, actor: str = "system", dry_run: bool = False) -> ImportReport:
        """Restore the configuration of an earlier revision (``ui`` objects only: what the file manages stays).
        Secrets are not part of history: a source deleted since then comes back needing its secrets re-entered."""
        snap = self.history_snapshot(revision)
        if snap is None:
            raise KeyError(revision)
        return self.import_document(snap, replace=True, actor=actor, dry_run=dry_run,
                                    summary=f"revert to revision {revision}", renames=self._undo_renames(revision, snap))

    def renames_since(self, revision: int) -> list[tuple[str, str, str]]:
        """(kind, old name, new name) of every rename after ``revision``, oldest first (also those a revert did). The
        running server moves its runtime state by this list when it applies a configuration (#230)."""
        try:
            log_ = json.loads(self.meta(RENAMES_META) or "[]")
        except ValueError:
            return []
        return [(k, old, new) for rev, k, old, new in log_ if rev > revision]

    def _record_renames(self, rev: int, renames: Iterable[tuple[str, str, str]]) -> None:
        """Inside the transaction that did them; kept as long as the history is."""
        kept = [e for e in json.loads(self.meta(RENAMES_META) or "[]") if e[0] > rev - HISTORY_KEEP]
        self._set_meta(RENAMES_META, json.dumps(kept + [[rev, *r] for r in renames]))

    def _undo_renames(self, revision: int, snap: Mapping[str, Any]) -> list[tuple[str, str, str]]:
        """The renames that take the objects of ``snap`` (the configuration of ``revision``) back to the names they
        had then, newest first: one step at a time, so that names two objects swapped come back right too."""
        _, objects = self._declared(snap)
        known = {(kind, oid) for kind, rows in objects.items() for oid, _ in rows}
        first: dict[tuple[str, str], tuple[str, str]] = {}  # (kind, name now) -> (kind, name at ``revision``)
        steps = []
        for kind, old, new in self.renames_since(revision):
            origin = first.pop((kind, old), (kind, old))
            first[(kind, new)] = origin
            if origin in known:
                steps.append((kind, new, old))
        return steps[::-1]

    # ---- secrets -------------------------------------------------------------------

    def set_secret(self, kind: str, owner: str, name: str, value: str, *, actor: str = "system") -> int:
        """Store (encrypted) a secret of an object or section. Write-only: there is
        no API that returns the value except ``get_secret`` for the plugin runtime."""
        if not value:
            raise ConfigError("an empty secret is not stored (delete it instead)")
        if not re.fullmatch(r"[A-Za-z0-9_]+", name or ""):
            raise ConfigError("a secret name is letters, digits and '_'")
        if kind == "settings":
            if owner not in SECTIONS:
                raise ConfigError(f"unknown settings section {owner!r} (known: {', '.join(SECTIONS)})")
        elif kind not in OBJECT_KINDS:
            raise ConfigError(f"unknown secret owner kind {kind!r}")
        nonce, ct = self.box.encrypt(kind, owner, name, value)
        with self.db.transaction():
            if kind in OBJECT_KINDS and self.get_object(kind, owner) is None:
                raise KeyError(f"{kind}/{owner}")
            self.db.execute(
                "INSERT INTO secrets (kind, owner, name, nonce, ciphertext, key_id, updated) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(kind, owner, name) DO UPDATE SET nonce=excluded.nonce, "
                "ciphertext=excluded.ciphertext, key_id=excluded.key_id, updated=excluded.updated",
                (kind, owner, name, nonce, ct, self.box.key_id, time.time()))
            rev = self._committed(f"set secret {kind}/{owner}/{name}", actor)
        self._notify(rev)
        return rev

    def delete_secret(self, kind: str, owner: str, name: str, *, actor: str = "system") -> int:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=? AND name=?", (kind, owner, name))
            if cur.rowcount == 0:
                raise KeyError(f"{kind}/{owner}/{name}")
            rev = self._committed(f"delete secret {kind}/{owner}/{name}", actor)
        self._notify(rev)
        return rev

    def get_secret(self, kind: str, owner: str, name: str) -> str | None:
        """Decrypted value, None if not stored. Raises ``NeedsReentry``."""
        r = self.db.one("SELECT nonce, ciphertext, key_id FROM secrets WHERE kind=? AND owner=? AND name=?",
                        (kind, owner, name))
        if r is None:
            return None
        return self.box.decrypt(kind, owner, name, r["nonce"], r["ciphertext"])

    def secret_info(self, kind: str | None = None, owner: str | None = None) -> list[dict[str, Any]]:
        """What the API may show: ``{"kind","owner","name","set": True,"updated","needs_reentry"}``,
        never a value."""
        sql, args = "SELECT kind, owner, name, key_id, updated FROM secrets", []
        conds = []
        if kind:
            conds.append("kind=?"); args.append(kind)
        if owner:
            conds.append("owner=?"); args.append(owner)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        out = []
        for r in self.db.query(sql + " ORDER BY kind, owner, name", args):
            ok = self._decryptable(r["kind"], r["owner"], r["name"])
            out.append({"kind": r["kind"], "owner": r["owner"], "name": r["name"], "set": True,
                        "updated": r["updated"], "needs_reentry": not ok})
        return out

    def _decryptable(self, kind: str, owner: str, name: str) -> bool:
        try:
            self.get_secret(kind, owner, name)
            return True
        except NeedsReentry:
            return False

    def page_secret(self, name: str) -> str | None:
        """A write-only value stored for a page (the Wi-Fi password of a ``qr`` box, option ``password_secret``), found by
        its random name; the plugin-style runtime read, never an API. Raises ``NeedsReentry`` when it cannot be read."""
        r = self.db.one("SELECT owner, nonce, ciphertext FROM secrets WHERE kind='pages' AND name=?", (name,))
        if r is None:
            return None
        return self.box.decrypt("pages", r["owner"], name, r["nonce"], r["ciphertext"])

    def prune_page_secrets(self, page: str, doc: Any, *, actor: str = "system") -> None:
        """Drop the stored values of ``page`` that no box of ``doc`` names any more."""
        keep: set[str] = set()
        for b in (doc.get("boxes") if isinstance(doc, dict) else None) or []:
            o = b.get("options") if isinstance(b, dict) else None
            if isinstance(o, dict) and isinstance(o.get("password_secret"), str):
                keep.add(o["password_secret"])
        for name, _ in self.secret_names("pages", page):
            if name not in keep:
                self.delete_secret("pages", page, name, actor=actor)

    def secret_names(self, kind: str, owner: str) -> list[tuple[str, float]]:
        return [(r["name"], r["updated"]) for r in
                self.db.query("SELECT name, updated FROM secrets WHERE kind=? AND owner=? ORDER BY name", (kind, owner))]

    def secret_lookup(self, kind: str, owner: str) -> Callable[[Mapping[str, Any], str], str | None]:
        """``lookup(section_config, name)``: a ``<name>_file`` / ``<name>_env`` key of the
        object wins (file-declared); else the stored value; else None.
        Raises ``NeedsReentry`` / ``ConfigError``."""
        def lookup(config: Mapping[str, Any], name: str) -> str | None:
            v = get_secret(config, name)
            if v is not None:
                return v
            return self.get_secret(kind, owner, name)
        return lookup

    def rekey(self, new_box: SecretBox, *, drop_undecryptable: bool = False, actor: str = "system") -> int:
        """Re-encrypt every secret under ``new_box`` in one transaction. Values that
        cannot be decrypted with the current key raise ``NeedsReentry`` unless
        ``drop_undecryptable`` (they are then deleted: re-entry needed anyway)."""
        with self.db.transaction():
            for r in self.db.query("SELECT kind, owner, name, nonce, ciphertext FROM secrets"):
                try:
                    v = self.box.decrypt(r["kind"], r["owner"], r["name"], r["nonce"], r["ciphertext"])
                except NeedsReentry:
                    if not drop_undecryptable:
                        raise
                    self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=? AND name=?",
                                    (r["kind"], r["owner"], r["name"]))
                    continue
                nonce, ct = new_box.encrypt(r["kind"], r["owner"], r["name"], v)
                self.db.execute("UPDATE secrets SET nonce=?, ciphertext=?, key_id=?, updated=? "
                                "WHERE kind=? AND owner=? AND name=?",
                                (nonce, ct, new_box.key_id, time.time(), r["kind"], r["owner"], r["name"]))
            rev = self._committed("rekey secrets", actor)
        self.box = new_box
        self._notify(rev)
        return rev

    # ---- bootstrap import / export -----------------------------------------------------

    def _declared(self, data: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, list[tuple[str, Any]]]]:
        """Split a validated bootstrap mapping into sections and ordered objects."""
        sections: dict[str, Any] = {}
        self._disabled_in_doc = set()
        for s in SECTIONS:
            if s in data:
                sections[s] = data[s]
        if "timezone" in data and "timezone" not in (sections.get("general") or {}):
            sections["general"] = {**(sections.get("general") or {}), "timezone": data["timezone"]}
        objects: dict[str, list[tuple[str, Any]]] = {k: [] for k in OBJECT_KINDS}
        seen: set[str] = set()
        for p in data.get("plugins", []):
            if p["id"] in seen:
                raise ConfigError(f"plugins: duplicate id {p['id']!r}")
            seen.add(p["id"])
            doc = _norm(dict(p))
            if doc.pop("enabled", True) is False:  # exports mark a disabled source so a revert/import restores it
                self._disabled_in_doc.add(p["id"])
            objects["plugins"].append((p["id"], doc))
        objects["pages"] = [(k, _norm(v)) for k, v in data.get("pages", {}).items()]
        objects["display_configs"] = [(k, _norm(v)) for k, v in data.get("displays", {}).items()]
        for kind in ("dashboards", "themes", "schedules", "webhooks"):
            objects[kind] = [(k, _norm(v)) for k, v in data.get(kind, {}).items()]
        return {k: _norm(v) for k, v in sections.items()}, objects

    def import_bootstrap(self, data: Mapping[str, Any], *, actor: str = "file") -> ImportReport:
        """Make the store match the bootstrap file: every declared object is written
        with origin ``file`` (winning over a ``ui`` object of the same id), every
        ``file`` object no longer declared is deleted. ``ui`` objects are never
        touched otherwise. All or nothing: an inconsistent file changes nothing."""
        validate_dict(data)
        sections, objects = self._declared(data)
        rep = ImportReport()
        with self.db.transaction():
            for s in SECTIONS:
                cur = self.get_section(s)
                if s in sections:
                    if cur is None:
                        rep.added.append(f"section {s}")
                    elif cur[1] == "ui":
                        rep.overridden.append(f"section {s}")
                    elif cur[0] != sections[s]:
                        rep.updated.append(f"section {s}")
                    else:
                        continue
                    self._put_section(s, sections[s], "file")
                elif cur and cur[1] == "file":
                    self.db.execute("DELETE FROM settings WHERE section=?", (s,))
                    self.db.execute("DELETE FROM secrets WHERE kind='settings' AND owner=?", (s,))
                    rep.removed.append(f"section {s}")
            for kind in OBJECT_KINDS:
                declared = dict(objects[kind])
                existing = {o.id: o for o in self.list_objects(kind)}
                for pos, (oid, doc) in enumerate(objects[kind]):
                    cur = existing.get(oid)
                    label = f"{kind}/{oid}"
                    if cur is None:
                        rep.added.append(label)
                    elif cur.origin == "ui":
                        rep.overridden.append(label)
                        log.warning("%s was changed in the web interface/CLI but the configuration file "
                                    "declares it: the file wins", label)
                    elif cur.doc != doc or cur.position != pos or not cur.enabled:
                        rep.updated.append(label)
                    else:
                        continue
                    self.db.execute(
                        f"INSERT INTO {kind} (id, json, origin, enabled, position, updated) VALUES (?,?,'file',1,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET json=excluded.json, origin='file', enabled=1, "
                        "position=excluded.position, updated=excluded.updated",
                        (oid, _dumps(doc), pos, time.time()))
                for oid, cur in existing.items():
                    if cur.origin == "file" and oid not in declared:
                        self.db.execute(f"DELETE FROM {kind} WHERE id=?", (oid,))
                        self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=?", (kind, oid))
                        rep.removed.append(f"{kind}/{oid}")
            self._check()
            rev = self._committed("bootstrap file: " + (", ".join(
                rep.added + rep.updated + rep.overridden + rep.removed) or "no change"), actor) if rep.changed else None
        if rev is not None:
            self._notify(rev)
        return rep

    def import_document(self, data: Mapping[str, Any], *, replace: bool = False, actor: str = "system",
                        dry_run: bool = False, summary: str = "import",
                        renames: Sequence[tuple[str, str, str]] = ()) -> ImportReport:
        """``ttywall config import``: load a YAML document as ``ui`` objects. Objects
        the file manages are left alone (reported in ``skipped``). ``replace``
        also deletes ``ui`` objects the document does not declare. ``dry_run`` applies the document inside a
        transaction that is rolled back and reports what would change (``ImportReport.diff``)."""
        validate_dict(data)
        self.check_page_options(data.get("pages") or {}, data.get("plugins") or ())
        sections, objects = self._declared(data)
        rep = ImportReport()
        try:
            return self._import_document(rep, sections, objects, replace, actor, dry_run, summary, renames)
        except _DryRun:
            return rep

    def _import_document(self, rep: ImportReport, sections: dict, objects: dict, replace: bool, actor: str,
                         dry_run: bool, summary: str, renames: Sequence[tuple[str, str, str]]) -> ImportReport:
        with self.db.transaction():
            before = self._export(False) if dry_run else None
            for kind, name, then in renames:
                cur = self.get_object(kind, name)
                if cur and not cur.locked and self.get_object(kind, then) is None:
                    move_row(self, kind, name, then)
                    rep.renamed.append((kind, name, then))
            for s, doc in sections.items():
                cur = self.get_section(s)
                if cur and cur[1] == "file":
                    rep.skipped.append(f"section {s}")
                    continue
                if cur is None:
                    rep.added.append(f"section {s}")
                elif cur[0] != doc:
                    rep.updated.append(f"section {s}")
                else:
                    continue
                self._put_section(s, doc, "ui")
            for kind in OBJECT_KINDS:
                existing = {o.id: o for o in self.list_objects(kind)}
                for oid, doc in objects[kind]:
                    cur = existing.get(oid)
                    if cur and cur.locked:
                        rep.skipped.append(f"{kind}/{oid}")
                        continue
                    en = int(not (kind == "plugins" and oid in self._disabled_in_doc))
                    if cur and cur.doc == doc and int(cur.enabled) == en:
                        continue
                    (rep.updated if cur else rep.added).append(f"{kind}/{oid}")
                    pos = cur.position if cur else self._next_position(kind)
                    self.db.execute(
                        f"INSERT INTO {kind} (id, json, origin, enabled, position, updated) VALUES (?,?,'ui',?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET json=excluded.json, enabled=excluded.enabled, "
                        "updated=excluded.updated",
                        (oid, _dumps(doc), en, pos, time.time()))
                if replace:
                    declared = {oid for oid, _ in objects[kind]}
                    for oid, cur in existing.items():
                        if cur.origin == "ui" and oid not in declared:
                            self.db.execute(f"DELETE FROM {kind} WHERE id=?", (oid,))
                            self.db.execute("DELETE FROM secrets WHERE kind=? AND owner=?", (kind, oid))
                            rep.removed.append(f"{kind}/{oid}")
            if replace:
                for s in SECTIONS:
                    cur = self.get_section(s)
                    if cur and cur[1] == "ui" and s not in sections:
                        self.db.execute("DELETE FROM settings WHERE section=?", (s,))
                        self.db.execute("DELETE FROM secrets WHERE kind='settings' AND owner=?", (s,))
                        rep.removed.append(f"section {s}")
            self._check()
            for rid in [r.split("/", 1)[1] for r in rep.removed if r.startswith("plugins/")]:
                refs = source_refs(self, rid)  # after the whole document: pages it removes or rewrites count
                if refs:
                    raise SourceInUse(rid, refs)
            if dry_run:
                import difflib

                dump = lambda d: _yaml_dump(d).splitlines()  # noqa: E731
                rep.diff = "\n".join(difflib.unified_diff(dump(before), dump(self._export(False)), "current",
                                                          "after import", lineterm="", n=2))
                raise _DryRun
            back = [f"{k}/{name} -> {then}" for k, name, then in rep.renamed]
            rev = self._committed(summary + ": " + (", ".join(rep.added + rep.updated + rep.removed + back) or "no change"),
                                  actor) if rep.changed or back else None
            if rev is not None and rep.renamed:
                self._record_renames(rev, rep.renamed)
        if rev is not None:
            self._notify(rev)
        return rep

    def export(self, *, placeholders: bool = True) -> dict[str, Any]:
        """Everything in the bootstrap file's shape. Secrets never appear; with
        ``placeholders`` each stored secret becomes ``<name>_file: /secrets/<owner>/<name>``
        so the document can be loaded elsewhere."""
        with self.db.read():
            return self._export(placeholders)

    def _export(self, placeholders: bool) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, (doc, _origin) in self.sections().items():
            doc = json.loads(json.dumps(doc))
            if placeholders and isinstance(doc, dict):
                for sname, _ in self.secret_names("settings", name):
                    if f"{sname}_file" not in doc and f"{sname}_env" not in doc:
                        doc[f"{sname}_file"] = f"/secrets/{name}/{sname}"
            out[name] = doc
        plugins = []
        for o in self.list_objects("plugins"):
            doc = dict(o.doc)
            if not o.enabled:
                doc["enabled"] = False
            if placeholders:
                for sname, _ in self.secret_names("plugins", o.id):
                    if f"{sname}_file" not in doc and f"{sname}_env" not in doc:
                        doc[f"{sname}_file"] = f"/secrets/{o.id}/{sname}"
            plugins.append(doc)
        if plugins:
            out["plugins"] = plugins
        for kind in ("pages", "display_configs", "dashboards", "themes", "schedules", "webhooks"):
            objs = self.list_objects(kind)
            if objs:
                out[FILE_KEY[kind]] = {o.id: o.doc for o in objs}
        return out

    # ---- snapshot ------------------------------------------------------------------------

    def snapshot(self) -> Config:
        from ttywall.settings.snapshot import build_snapshot

        return build_snapshot(self)

    # ---- runtime state (state.json) ---------------------------------------------------------

    def runtime_read(self) -> dict[str, Any] | None:
        """The PoC's state.json document ({"version","acks","mute","displays"}), or None."""
        rows = self.db.query("SELECT key, json FROM runtime")
        if not rows:
            return None
        try:
            return {r["key"]: json.loads(r["json"]) for r in rows}
        except ValueError:
            return None

    def runtime_write(self, data: Mapping[str, Any]) -> None:
        now = time.time()
        with self.db.transaction() as c:
            c.execute("DELETE FROM runtime")
            for k, v in data.items():
                c.execute("INSERT INTO runtime (key, json, updated) VALUES (?,?,?)", (k, _dumps(v), now))

    def import_state_json(self, path: str | os.PathLike[str]) -> bool:
        """One-time import of a PoC ``state.json``; the file is renamed to
        ``state.json.imported``. Returns True if something was imported."""
        p = Path(path)
        if not p.is_file() or self.meta("state_json_imported"):
            return False
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            log.warning("not importing unreadable state file %s: %s", p, e)
            return False
        with self.db.transaction():
            self.runtime_write(data)
            self._set_meta("state_json_imported", str(time.time()))
        try:
            os.replace(p, str(p) + ".imported")
        except OSError as e:
            log.warning("imported %s but cannot rename it: %s", p, e.strerror)
        log.info("imported runtime state from %s", p)
        return True

    # ---- audit ------------------------------------------------------------------------------

    def audit(self, actor: str, action: str, target: str | None = None, address: str | None = None) -> None:
        self.db.execute("INSERT INTO audit (at, actor, action, target, address) VALUES (?,?,?,?,?)",
                        (time.time(), actor, action, target, address))
        self.db.execute("DELETE FROM audit WHERE at < ?", (time.time() - 90 * 86400,))
