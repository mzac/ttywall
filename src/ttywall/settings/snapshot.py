"""Settings store -> typed ``Config`` (the object the rest of the code runs on).

The store's sections and objects are put back into the bootstrap file's shape and
validated by the same ``build_config`` as a file, so a UI-built set-up and a file
are interchangeable and ``app.apply_config`` needs no second code path.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from ttywall.config import Config, ConfigError, build_config


def snapshot_data(store: Any) -> dict[str, Any]:
    proc = store.process
    data: dict[str, Any] = {}
    if proc.server:
        data["server"] = proc.server
    if proc.plugin_dirs:
        data["plugin_dirs"] = list(proc.plugin_dirs)
    for name, (doc, _origin) in store.sections().items():
        data[name] = doc
    plugins = [o.doc for o in store.list_objects("plugins", only_enabled=True)]
    if plugins:
        data["plugins"] = plugins
    pages = {o.id: o.doc for o in store.list_objects("pages", only_enabled=True)}
    if pages:
        data["pages"] = pages
    displays = {o.id: o.doc for o in store.list_objects("display_configs", only_enabled=True)}
    # paired displays (the ``displays`` table) are displays too: the settings object of the same id or name
    # (pages, rotate) applies to them, and a paired display with none gets the defaults
    by_name = {k.lower(): v for k, v in displays.items()}
    for r in store.db.query("SELECT id, name FROM displays ORDER BY created, id"):
        displays[r["id"]] = displays.get(r["id"]) or by_name.get(r["name"].lower()) or {}
    if displays:
        data["displays"] = displays
    return data


def build_snapshot(store: Any) -> Config:
    """Raises ``ConfigError`` when the stored configuration is inconsistent.
    Reads in one SQLite read transaction, so a concurrent writer (the CLI) can
    never produce a half-old, half-new snapshot."""
    with store.db.read():
        rev = store.revision
        drev = int(store.meta("displays_revision") or 0)
        data = snapshot_data(store)
        secret_revs = {o.id: tuple(store.secret_names("plugins", o.id)) for o in store.list_objects("plugins")}
    _refuse_clear_secrets(store, data.get("plugins", ()))
    cfg = build_config(data, Path(store.process.config_path) if store.process.config_path else None,
                       data_dir=store.process.data_dir)
    cfg.revision = rev
    cfg.displays_revision = drev
    cfg.secret_lookup_factory = store.secret_lookup
    cfg.plugins = [dataclasses.replace(p, secret_rev=secret_revs.get(p.id, ())) for p in cfg.plugins]
    return cfg


def _refuse_clear_secrets(store: Any, plugins: Any) -> None:
    """A plugin's secret option given as a plain value would sit unencrypted in the
    database, the history and the export: refused (3.4, 3.9). The options are then
    checked against the plugin's ``config_schema`` (the same check the runtime makes),
    so a bad source is refused when it is saved, not when it starts. Unknown types
    pass here; the runtime reports them on the source."""
    import jsonschema

    from ttywall.plugins.base import describe_invalid, validate_options

    for doc in plugins:
        cls = store.plugin_class(str(doc.get("type", "")))
        for name in (list(cls.secrets) if cls is not None else []):
            if name in doc:
                raise ConfigError(
                    f"plugins/{doc.get('id')}: {name!r} is a secret and is never stored in clear: use "
                    f"'ttywall config secret set plugins/{doc.get('id')} {name}' or {name}_file / {name}_env")
        if cls is None:
            continue
        try:
            validate_options(cls, doc)
        except jsonschema.ValidationError as e:
            # the message may quote values (a secret typed into the wrong field): location and rule only
            raise ConfigError(f"plugins/{doc.get('id')}: invalid option {describe_invalid(e)}") from None


__all__ = ["ConfigError", "build_snapshot", "snapshot_data"]
