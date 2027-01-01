"""#230: rename of sources, dashboards, themes and schedules rewrites every reference."""

from __future__ import annotations

import json
import re

import pytest

from ttywall.config import CONFIG_SCHEMA, ConfigError
from ttywall.plugins.base import PluginRegistry
from ttywall.render.themes import BUILTIN
from ttywall.settings import LockedError
from ttywall.settings import rename as R
from ttywall.core import pageoptions
from ttywall.core.template import rename_source
from ttywall.core.wxkinds import WX_KINDS

from tests.settings.test_store import open_store

CORE_WIDGETS = ("value", "machines", "note", "template", "strip", "timeline", "sla", "backups", "qr", "problems", "messages",
                "wind", "trend", "suntimes", "forecast", "history", *WX_KINDS)
LOOKS_LIKE_A_REFERENCE = re.compile(
    r"source|dashboard|theme|schedule|camera|^from$|forecast|fallback|lamps|^kpi|^keys$|target|products")


def _schema_paths(schema, path, root, out):
    if not isinstance(schema, dict):
        return
    ref = schema.get("$ref", "")
    if ref.startswith("#/$defs/"):
        _schema_paths(root.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {}), path, root, out)
    for key, sub in (schema.get("properties") or {}).items():
        if LOOKS_LIKE_A_REFERENCE.search(key):
            out.add(f"{path}.{key}")
        _schema_paths(sub, f"{path}.{key}", root, out)
    for word, suffix in (("items", "[]"), ("additionalProperties", ".*")):
        if isinstance(schema.get(word), dict):
            _schema_paths(schema[word], path + suffix, root, out)
    for word in ("anyOf", "oneOf", "allOf"):
        for sub in schema.get(word) or ():
            _schema_paths(sub, path, root, out)


def test_every_property_that_looks_like_a_reference_is_listed():
    found: set[str] = set()
    _schema_paths(CONFIG_SCHEMA, "config", CONFIG_SCHEMA, found)
    for w in CORE_WIDGETS:
        schema = pageoptions.core_schema(w) or {}
        _schema_paths(schema, f"widget:{w}", schema, found)
    reg = PluginRegistry()
    reg.load_builtins()
    for name in reg.names():
        cls = reg.get(name)
        _schema_paths(cls.config_schema, f"plugin:{name}", cls.config_schema, found)
        for w, factory in (cls.widgets or {}).items():
            schema = getattr(factory, "options_schema", None) or {}
            _schema_paths(schema, f"widget:{name}.{w}", schema, found)
    known = set(R.NOT_REFERENCES).union(*R.REFERENCES.values())
    assert not found - known, "add these to settings/rename.py (REFERENCES and rewrite, or NOT_REFERENCES)"


# ---- a configuration that names a source in every way ----------------------------------------------------------

OLD = "oldsrc"
HA = {"id": OLD, "type": "homeassistant", "url": "http://ha.example.com:8123", "entities": ["sensor.example"]}


def _box(widget, row, **options):
    return {"widget": widget, "at": [0, row, 12, 2], **({"options": options} if options else {})}


def build(st):
    st.put_object("plugins", OLD, HA)
    st.put_object("plugins", "tm", {"id": "tm", "type": "timer"})
    st.put_object("plugins", "sun", {"id": "sun", "type": "energy", "source": OLD, "pv": "sensor.example_pv"})
    st.put_object("plugins", "np", {"id": "np", "type": "nowplaying", "mode": "homeassistant", "source": OLD,
                                   "entities": ["media_player.example"]})
    st.put_object("plugins", "plot", {"id": "plot", "type": "garden", "sensors": [
        {"layer": "3-9", "value": "moisture", "source": OLD, "fact": "a"}]})
    st.put_object("plugins", "eol", {"id": "eol", "type": "endoflife", "products": [f"debian:fact:{OLD}.version"]})
    st.put_object("plugins", "adv", {"id": "adv", "type": "advisories",
                                     "cpes": [f"example:server:fact:{OLD}.version"]})
    text = f"{{{{ {OLD}.status }}}} {{% if fact('{OLD}', 'k') %}}x{{% endif %}} {{{{ count(problems, source='{OLD}') }}}}"
    boxes = [
        _box(f"{OLD}.states", 0),
        _box("value", 2, source=OLD, fact="a"),
        _box("value", 4, values=[{"source": OLD, "fact": "a"}]),
        _box("strip", 6, sources=[OLD]),
        _box("timeline", 8, sources=[{"source": OLD}]),
        _box("sla", 10, sources=[OLD]),
        _box("backups", 12, sources=[OLD]),
        _box("template", 14, text=text),
        _box("history", 16, source=OLD, rows=[{"source": OLD, "fact": "a"}]),
        _box("strip", 18, sources=[{"source": OLD, "label": "HA"}]),
        _box("tm.big", 20, **{"from": [OLD]}),
        _box("tm.list", 22, **{"from": [OLD]}),
        _box("tm.tile", 24, **{"from": [OLD]}),
        _box("timeline", 26, sources=[OLD]),
        _box("sla", 28, sources=[{"source": OLD}]),
        _box("machines", 30, rows=[{"name": "Saw", "source": OLD, "fact": "a"}]),
        *(_box(w, 32 + 2 * i, source=OLD) for i, w in enumerate(w for w in ("wind", "trend", "suntimes", "forecast",
                                                                               *WX_KINDS))),
    ]
    rows = 32 + 2 * (4 + len(WX_KINDS))
    st.put_object("pages", "boxes", {"grid": {"cols": 12, "rows": rows}, "boxes": boxes})
    st.put_object("pages", "weather", {"graphics": {"scene": "weather", "source": OLD, "forecast": OLD,
                                                    "fallback": [OLD]}})
    st.put_object("pages", "night", {"graphics": {"scene": "tonight", "source": OLD, "conditions": OLD,
                                                  "satellites": OLD, "space": OLD}})
    st.put_object("pages", "home", {"graphics": {"scene": "household", "source": OLD, "transit": OLD}})
    st.put_object("pages", "dome", {"graphics": {"scene": "observatory", "source": OLD, "sky": OLD}})
    st.put_object("pages", "door", {"graphics": {"scene": "makerspace", "source": OLD, "calendar": OLD, "printer": OLD,
                                                 "machines": [{"name": "Saw", "source": OLD, "fact": "a"}]}})
    st.put_object("pages", "day", {"graphics": {"scene": "daypicture", "source": OLD, "inputs": {"solar": f"{OLD}.pv_w"}}})
    st.put_object("pages", "clock", {"graphics": {"scene": "clock", "lamps": [
        {"label": "a", "source": OLD, "fact": "a"}]}})
    st.put_object("pages", "cams", {"graphics": {"scene": "cameras", "cameras": [
        f"{OLD}/camera.one", {"source": OLD, "camera": "camera.two"}, {"camera": f"{OLD}/camera.three"}]}})
    st.put_object("dashboards", "main", {"pages": ["boxes"], "kpi": [{"source": OLD, "fact": "a"}]})
    st.put_object("webhooks", "hook", {"secret_sha256": "0" * 64, "rules": [
        {"when": ['a == "b"'], "do": {"camera": f"{OLD}/camera.one"}},
        {"when": ['a == "c"'], "do": {"counter": {"board": f"{OLD}/counter"}}}]})
    st.set_section("rules", [{"match": {"source": OLD}, "action": "ignore"}])
    st.set_section("problems", {"sources": {OLD: {"never_flash": True}}})


def _doc_paths(node, path, out):
    out.add(path)
    if isinstance(node, dict):
        for k, v in node.items():
            _doc_paths(v, f"{path}.{k}", out)
    elif isinstance(node, list):
        for v in node:
            _doc_paths(v, path + "[]", out)


def paths_of(doc):
    """The export in the notation of ``REFERENCES``."""
    out: set[str] = set()
    types = {p["id"]: p["type"] for p in doc.get("plugins", ())}
    for p in doc.get("plugins", ()):
        _doc_paths(p, f"plugin:{p['type']}", out)
    for name, value in doc.items():
        if name in ("pages", "dashboards", "displays", "schedules", "webhooks"):
            for obj in value.values():
                _doc_paths(obj, f"config.{name}.*", out)
        elif name != "plugins":
            _doc_paths(value, f"config.{name}", out)
    for page in doc.get("pages", {}).values():
        for b in page.get("boxes", ()):
            head, dot, tail = b["widget"].partition(".")
            _doc_paths(b.get("options", {}), f"widget:{types[head]}.{tail}" if dot else f"widget:{head}", out)
    return out


def test_source_rename_rewrites_every_reference_in_one_revision(tmp_path):
    st = open_store(tmp_path)
    build(st)
    st.set_secret("plugins", OLD, "token", "a-token-value")
    missing = R.REFERENCES["plugins"] - paths_of(st.export())
    assert not missing, "add an example of these to build()"
    before, rev = st.export(), st.revision
    positions = [o.id for o in st.list_objects("plugins")]

    dry = R.rename(st, "plugins", OLD, "newsrc", dry_run=True)
    assert st.export() == before and st.revision == rev

    res = R.rename(st, "plugins", OLD, "newsrc")
    assert res.updated == dry.updated and not res.warnings
    assert {"pages/boxes", "pages/weather", "pages/clock", "pages/cams", "dashboards/main", "webhooks/hook",
            "plugins/sun", "plugins/plot", "plugins/eol", "section rules", "section problems"} <= set(res.updated)
    assert st.revision == rev + 1
    assert OLD not in json.dumps(st.export(placeholders=False))
    assert st.get_secret("plugins", "newsrc", "token") == "a-token-value"
    assert st.get_secret("plugins", OLD, "token") is None
    assert [o.id for o in st.list_objects("plugins")] == ["newsrc" if i == OLD else i for i in positions]

    rep = st.revert(rev)
    assert rep.renamed == [("plugins", "newsrc", OLD)]
    assert st.export() == before
    assert st.get_secret("plugins", OLD, "token") == "a-token-value"


def test_dashboard_theme_and_schedule(tmp_path):
    st = open_store(tmp_path)
    theme = {"palette": list(BUILTIN["dark16"].palette)}
    st.put_object("themes", "oldtheme", theme)
    st.put_object("pages", "p", {"boxes": []})
    st.put_object("dashboards", "olddash", {"pages": ["p"], "theme": "oldtheme", "keys": {"r": {"dashboard": "olddash"}}})
    st.put_object("display_configs", "tv", {"dashboard": "olddash", "theme": "oldtheme", "keyboard": {
        "dashboards": ["olddash"], "keys": {"t": {"dashboard": "olddash"}}}})
    st.put_object("schedules", "oldsched", {"start": "01:00", "end": "02:00",
                                            "set": {"dashboard": "olddash", "theme": "oldtheme"}})
    st.put_object("webhooks", "hook", {"secret_sha256": "0" * 64, "rules": [
        {"when": ['a == "b"'], "do": {"dashboard": "olddash"}}]})
    paths = paths_of(st.export())
    assert not R.REFERENCES["dashboards"] - paths
    assert not R.REFERENCES["themes"] - paths - {"config.server.theme"}

    R.rename(st, "dashboards", "olddash", "newdash")
    R.rename(st, "themes", "oldtheme", "newtheme")
    R.rename(st, "schedules", "oldsched", "newsched")
    text = json.dumps(st.export())
    assert not [n for n in ("olddash", "oldtheme", "oldsched") if n in text]
    assert st.get_object("schedules", "newsched") is not None


def test_refusals(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "a", {"id": "a", "type": "clock"})
    st.put_object("plugins", "b", {"id": "b", "type": "clock"})
    with pytest.raises(KeyError):
        R.rename(st, "plugins", "nope", "c")
    for bad in ("b", "self", "webhooks"):
        with pytest.raises(R.NameTaken):
            R.rename(st, "plugins", "a", bad)
    with pytest.raises(ConfigError):
        R.rename(st, "plugins", "a", "has space")
    with pytest.raises(ConfigError):
        R.rename(st, "themes", "a", "x/y")


def test_file_objects(tmp_path):
    st = open_store(tmp_path)
    st.put_object("themes", "mine", {"palette": list(BUILTIN["dark16"].palette)})
    st.put_object("plugins", "ha", dict(HA, id="ha"))
    st.put_object("pages", "own", {"boxes": [{"widget": "ha.states", "at": [0, 0, 6, 6]}]})
    st.import_bootstrap({
        "plugins": [{"id": "fc", "type": "clock"}],
        "pages": {"filed": {"boxes": [{"widget": "ha.states", "at": [0, 0, 6, 6]}]}},
        "dashboards": {"wall": {"pages": ["filed"], "theme": "mine"}},
        "rules": [{"match": {"source": "h*"}, "action": "ignore"}],
    })
    before, rev = st.export(), st.revision
    with pytest.raises(LockedError):
        R.rename(st, "plugins", "fc", "other")
    with pytest.raises(LockedError, match="dashboards/wall"):  # the file would name a theme that does not exist
        R.rename(st, "themes", "mine", "yours")
    assert st.export() == before and st.revision == rev

    res = R.rename(st, "plugins", "ha", "newsrc")  # a source is renamed, with a warning
    assert res.updated == ["pages/own"]
    assert any("pages/filed" in w and "'ha'" in w for w in res.warnings)
    assert any("'h*'" in w for w in res.warnings)
    assert st.get_object("pages", "filed").doc["boxes"][0]["widget"] == "ha.states"


def test_reverts_across_renames_keep_each_secret_with_its_source(tmp_path):
    st = open_store(tmp_path)
    for i in ("a", "b"):
        st.put_object("plugins", i, dict(HA, id=i, url=f"http://{i}.example.com:8123"))
        st.set_secret("plugins", i, "token", f"token-of-{i}")
    rev, before = st.revision, st.export()

    def tokens():
        return {o.doc["url"][7]: st.get_secret("plugins", o.id, "token") for o in st.list_objects("plugins")}

    right = {"a": "token-of-a", "b": "token-of-b"}
    for old, new in (("a", "c"), ("b", "a"), ("c", "b")):  # the two swap their names
        R.rename(st, "plugins", old, new)
    swapped, after = st.revision, st.export()
    assert after != before and tokens() == right
    st.revert(rev, dry_run=True)
    assert st.export() == after and len(st.renames_since(rev)) == 3
    st.revert(rev)
    assert st.export()["plugins"] == before["plugins"] and tokens() == right
    st.revert(swapped)  # undo the undo
    assert {p["id"]: p["url"] for p in st.export()["plugins"]} == {p["id"]: p["url"] for p in after["plugins"]}
    assert tokens() == right


def test_page_rename_is_undone_by_a_revert(tmp_path):
    st = open_store(tmp_path)
    st.put_object("pages", "one", {"boxes": []})
    rev = st.revision
    st.rename_page("one", "two")
    assert st.renames_since(rev) == [("pages", "one", "two")]
    assert st.revert(rev).renamed == [("pages", "two", "one")]


def test_running_timers_follow_their_source():
    from ttywall.core import timers as T

    eng = T.TimerEngine(lambda: 1000.0)
    eng.configure("tm", T.parse_defs("tm", {"timers": [{"id": "tea", "kind": "timer", "duration": "5m"}]}))
    eng.command("tm/tea", "start")
    quick = eng.quick("egg", 60, source="tm")
    eng.rename_source("tm", "kitchen")
    assert eng.state("kitchen/tea") and eng.sources() == ["kitchen"]
    assert {d.source for d in eng.defs("kitchen")} == {"kitchen"} and len(eng.defs("kitchen")) == 2
    assert quick and not eng.state("tm/tea")
