"""Issue #794: every YAML snippet of docs/laboratory.md imports into the real settings store, loads as one bootstrap
file, passes each plugin's option checks and draws without a widget error."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ttywall.config import load_config
from ttywall.core.pageoptions import check_pages, plugin_types_of
from ttywall.core.state import Snapshot, Store
from ttywall.plugins.base import load_registry, validate_options
from ttywall.plugins.homeassistant import parse_threshold
from ttywall.plugins.mqtt_topic import Topics, parse_rule
from ttywall.plugins.rtl433 import parse_devices
from ttywall.render.layout import box_rects, parse_page, render_page
from ttywall.render.term import LINUX
from tests.conftest import FakeClock
from tests.render.test_layout import T0, info
from tests.web.test_m11 import call, wenv  # noqa: F401

DOC = Path(__file__).resolve().parents[1] / "docs" / "laboratory.md"
BLOCKS = [yaml.safe_load(b) for b in re.findall(r"^```yaml\n(.*?)^```", DOC.read_text(encoding="utf-8"), re.S | re.M)]
CORE = {"problems", "messages", "note"}


def _merged() -> dict:
    out: dict = {}
    for block in BLOCKS:
        for key, value in block.items():
            if isinstance(value, list):
                out.setdefault(key, []).extend(value)
            else:
                assert not set(value) & set(out.get(key, {})), f"two snippets declare the same {key}"
                out.setdefault(key, {}).update(value)
    return out


DATA = _merged()
PLUGINS = {p["id"]: p for p in DATA["plugins"]}
REG = load_registry(())


def test_snippets_are_found_and_ids_are_unique():
    assert len(BLOCKS) >= 8 and len(PLUGINS) == len(DATA["plugins"])


def test_options_pass_the_plugins_and_pages_the_widgets():
    for p in DATA["plugins"]:
        validate_options(REG.get(p["type"]), p)
    assert check_pages(DATA["pages"], plugin_types_of(DATA["plugins"])) == []
    # line formats that check_config does not parse, or that only run() reads
    for i, line in enumerate(PLUGINS["cold"]["topics"], 1):
        parse_rule(line, i)
    for line in PLUGINS["rooms_ha"]["thresholds"]:
        parse_threshold(line)
    parse_devices(PLUGINS["radio"]["devices"])


def test_snippets_import_one_at_a_time(tmp_path):
    from ttywall.settings.process import ProcessSettings
    from ttywall.settings.store import SettingsStore

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)), env={})
    for block in BLOCKS:
        assert not st.import_document(block).skipped


def test_loads_as_one_bootstrap_file(tmp_path, caplog):
    path = tmp_path / "lab.yaml"
    path.write_text(yaml.safe_dump(DATA), encoding="utf-8")
    cfg = load_config(path)
    assert set(cfg.pages) == set(DATA["pages"]) and "lab-door" in cfg.displays
    assert "the default is used" not in caplog.text


def test_the_freezer_limits_do_what_the_page_says():
    now = [T0]
    topics = Topics([parse_rule(line, i) for i, line in enumerate(PLUGINS["cold"]["topics"], 1)], clock=lambda: now[0])

    def states(**payloads):
        for topic, payload in payloads.items():
            topics.message(topic.replace("_", "/"), payload.encode(), False)
        return {r["name"]: r["severity"] for r in topics.rows(0)}

    got = states(lab_freezer_f1_temperature='{"value": -78}', lab_freezer_f2_temperature='{"value": -12}',
                 lab_fridge_r1_temperature='{"value": 12}', lab_coldroom_door="open")
    assert got == {"Freezer 1": "ok", "Freezer 2": "warn", "Fridge 1": "crit", "Cold room door": "warn"}
    now[0] += 901
    assert states()["Freezer 1"] == "unknown"


@pytest.mark.parametrize("name", sorted(DATA["pages"]))
def test_pages_draw(name):
    page = DATA["pages"][name]
    store = Store(clock=FakeClock(T0))
    store.pages = DATA["pages"]
    for sid, p in PLUGINS.items():
        store.register_source(sid, 60, widgets=REG.get(p["type"]).widgets)
        store.publish(sid, Snapshot(items=()))
    for box, _x, _y, w, h in box_rects(parse_page(name, page), 240, 65):
        if box.widget in CORE:
            continue
        sid, _, widget = box.widget.partition(".")
        hints = getattr(REG.get(PLUGINS[sid]["type"]).widgets[widget], "size_hints", None)
        if hints is not None:
            assert w - 2 >= hints.min[0] and h - 2 >= hints.min[1], f"{name}: {box.widget} {w}x{h} < {hints.min}"
    for cols, rows in ((240, 67), (160, 45), (40, 8)):
        text = "\n".join(render_page(store, name, cols, rows, LINUX, 0,
                                     info(page_name=name, page_count=1, now=T0)).text_lines())
        for bad in ("render error", "widget error", "does not exist", "no widget"):
            assert bad not in text, f"{name} {cols}x{rows}: {bad}"


async def test_snippets_import_in_the_web_interface_without_the_secret_lines(wenv):  # noqa: F811
    for block in BLOCKS:
        if "displays" in block:   # the page says to set the display on the Displays page
            block = {k: v for k, v in block.items() if k != "displays"}
        doc = {**block, "plugins": [{k: v for k, v in p.items() if not k.endswith("_env")}
                                    for p in block.get("plugins", [])]}
        st, d = await call(wenv, "post", "config/import", {"yaml": yaml.safe_dump(doc)})
        assert st == 200, d


def test_each_bench_timer_has_a_box_of_its_own():
    """The keys s, p, c and + act on the first timer of a box."""
    shown = [b["options"]["timers"] for b in DATA["pages"]["lab-timers"]["boxes"]]
    assert sorted(t for ts in shown for t in ts) == sorted(t["id"] for t in PLUGINS["timers"]["timers"])
    assert all(len(ts) == 1 for ts in shown)


def test_the_door_rule_matches_the_door():
    topics = Topics([parse_rule(line, i) for i, line in enumerate(PLUGINS["cold"]["topics"], 1)], clock=lambda: T0)
    topics.message("lab/coldroom/door", b"open", False)
    (item,) = REG.get("mqtt_topic")().snapshot(topics, 0, "", []).items
    assert DATA["rules"][0]["match"]["key"] == item.key
