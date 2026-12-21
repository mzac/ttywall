"""Video walls (#134): one page across several displays."""
from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from ttywall.config import ConfigError, build_config
from ttywall.core import walls as W
from ttywall.core.state import Store
from ttywall.render.cells import Grid
from ttywall.render.term import XTERM
from ttywall.transport.viewers import Viewer, ViewerRegistry

BASE = {
    "plugins": [{"id": "nas", "type": "clock"}],
    "pages": {"p1": {"boxes": [{"widget": "problems", "title": "WALLBOX", "at": [0, 0, 12, 12]}]},
              "p2": {"boxes": [{"widget": "problems", "title": "SECOND", "at": [0, 0, 12, 12]}]}},
    "displays": {"d1": {"pages": ["p1", "p2"]}, "d2": {}, "d3": {}, "d4": {}, "solo": {}},
}


def cfg(**walls):
    return build_config({**BASE, "walls": walls})


def test_slices_and_bezel_geometry():
    w = W.Wall("w", (("a", "b"), ("c", "d")), bezel_cols=2, bezel_rows=1)
    lay = W.layout(w, {"a": (40, 10), "b": (30, 10), "c": (40, 12), "d": (40, 12)})
    assert (lay.cols, lay.rows) == (40 + 2 + 40, 10 + 1 + 12)  # widest member per column, tallest per row
    assert lay.origin == {"a": (0, 0), "b": (42, 0), "c": (0, 11), "d": (42, 11)}
    assert W.layout(w, {}) is None
    full = Grid(10, 4)
    for y in range(4):
        full.set_run(0, y, "0123456789", 7, 0, False)
    g = W.slice_grid(full, 7, 1, 5, 2)  # reaches past the edge: blank there
    assert g.row_text(0) == "789  " and g.row_text(1) == "789  "


def test_config_checks():
    assert cfg(w={"grid": [["d1", "d2"]]})  # accepted
    with pytest.raises(ConfigError, match="unknown display"):
        cfg(w={"grid": [["d1", "nope"]]})
    with pytest.raises(ConfigError, match="same number"):
        cfg(w={"grid": [["d1", "d2"], ["d3"]]})
    with pytest.raises(ConfigError, match="also in wall"):
        cfg(a={"grid": [["d1", "d2"]]}, b={"grid": [["d2", "d3"]]})
    with pytest.raises(ConfigError, match="twice"):
        cfg(a={"grid": [["d1", "d1"]]})
    with pytest.raises(ConfigError, match="unknown page"):
        cfg(a={"grid": [["d1"]], "page": "zzz"})
    assert cfg().walls == {}  # default off


class Rig:
    def __init__(self, config, ids, size=(40, 12)):
        self.clock = FakeClock(1_800_000_000.0)
        self.store = Store(clock=self.clock)
        self.config = config
        self.store.pages = config.pages
        self.reg = ViewerRegistry(self.store, config, clock=self.clock, attach=lambda p: b"A")
        self.out: dict[str, list[bytes]] = {}
        self.v: dict[str, Viewer] = {}
        for i in ids:
            self.join(i, size)
        self.pass_()

    def join(self, i, size=(40, 12)):
        self.out[i] = []
        self.v[i] = Viewer(i, size[0], size[1], XTERM, "", self.out[i].append)
        self.reg.add(self.v[i])

    def pass_(self, dt=0.2):
        self.clock.advance(dt)
        self.reg.render_pass()

    def text(self, i):
        g = self.v[i].last_grid
        return [g.row_text(y) for y in range(g.rows)]


def test_page_spans_two_displays_and_matches_one_big_render():
    r = Rig(cfg(w={"grid": [["d1", "d2"]], "bezel": {"cols": 2}}), ["d1", "d2"])
    a, b = r.text("d1"), r.text("d2")
    assert "WALLBOX" in a[1] and "WALLBOX" not in b[1]
    solo_cfg = cfg()
    s = Rig(solo_cfg, ["solo"], size=(82, 12))
    big = s.text("solo")
    for y in range(1, 11):  # not the header and footer: they name the display
        assert a[y] == big[y][:40]
        assert b[y] == big[y][42:82]


def test_follows_the_lead_page_and_a_fixed_page():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.reg.command_page("d1", "p2")
    r.pass_()
    assert "SECOND" in r.text("d1")[1]
    r2 = Rig(cfg(w={"grid": [["d1", "d2"]], "page": "p2"}), ["d1", "d2"])
    assert "SECOND" in r2.text("d1")[1]


def test_member_missing_keeps_the_others_and_a_two_by_two_wall():
    r = Rig(cfg(w={"grid": [["d1", "d2"], ["d3", "d4"]]}), ["d1", "d2", "d3"])
    assert "WALLBOX" in r.text("d1")[1]
    r.reg.remove(r.v["d2"])
    r.pass_()
    assert "WALLBOX" in r.text("d1")[1] and r.text("d3")


def test_display_outside_a_wall_and_disabled_wall_are_unchanged():
    r = Rig(cfg(w={"grid": [["d1", "d2"]], "enabled": False}), ["d1", "d2"])
    assert "WALLBOX" in r.text("d2")[1]  # its own page, no slicing
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2", "solo"])
    assert "WALLBOX" in r.text("solo")[1]


def test_only_changes_are_sent():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    n = len(r.out["d2"])
    r.pass_(0.2)
    assert len(r.out["d2"]) == n


def test_without_the_lead_the_first_connected_member_drives_the_whole_wall():
    r = Rig(cfg(w={"grid": [["d1", "d2", "d3"]]}), ["d2", "d3"])
    r.v["d2"].page, r.v["d3"].page = "p2", "p1"
    r.reg.command_page("d2", "p2")
    r.pass_()
    assert r.v["d2"].last_key[2] == r.v["d3"].last_key[2] == "p2"  # the same page on every member, not each one's own


def test_a_message_for_one_member_keeps_the_boxes_lined_up():
    """A message for any member shows once on the whole wall, so every member slices the same render (a banner on one
    member's render alone would shift its rows against its neighbours)."""
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.store.messages.post("hello wall", target={"display": "d2"})
    r.pass_(1.0)
    assert r.v["d1"].last_key[:-2] == r.v["d2"].last_key[:-2]
    a, b = r.text("d1"), r.text("d2")
    assert any("hello wall" in row for row in a + b)
    top = next(y for y in range(12) if "WALLBOX" in a[y])
    assert "WALLBOX" not in b[top]
    assert b[top].strip()[:1] in ("─", "-", "+", "┐", "═", "╗", "┌")  # the same box border row on the right half


def test_wall_ids_and_page_rename(tmp_path):
    from ttywall.config import validate_dict

    with pytest.raises(ConfigError):
        validate_dict({"walls": {"lobby_file": {"grid": [["d1"]]}}})  # would read as a secret reference
    from ttywall.settings.process import ProcessSettings
    from ttywall.settings.store import SettingsStore

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    for pid, doc in BASE["pages"].items():
        st.put_object("pages", pid, doc, actor="t")
    for did in ("d1", "d2"):
        st.put_object("display_configs", did, {}, actor="t")
    st.set_section("walls", {"w": {"grid": [["d1", "d2"]], "page": "p2"}}, actor="t")
    with pytest.raises(ConfigError):
        st.delete_object("display_configs", "d2", actor="t")  # still in the wall
    assert "walls/w" in st.rename_page("p2", "second", actor="t")
    assert st.get_section("walls")[0]["w"]["page"] == "second"
    from types import SimpleNamespace
    from ttywall.web.api_layout import page_usage

    assert page_usage(SimpleNamespace(settings=st))["second"] == [{"kind": "wall", "id": "w", "detail": "wall w"}]


def test_identify_of_one_member_shows_its_id_and_the_others_keep_the_page():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    before = r.text("d1")
    assert r.reg.command_identify("d2")
    r.pass_()
    ident = "\n".join(r.text("d2"))
    assert "WALLBOX" not in ident and ident != "\n".join(r.text("d1"))
    assert r.text("d1") == before  # the other member is not touched
    r.pass_(6.0)  # the identify time runs out: the slice of the wall is back
    assert "WALLBOX" in "\n".join(r.text("d1")) and "\n".join(r.text("d2")) != ident
