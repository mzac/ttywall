"""External screensavers (#89): discovery, names in the settings, and the guard: only profile glyphs and 16 colours
reach the screen, a raising or slow saver raises out of ``draw`` (the display then shows its dashboard)."""
from __future__ import annotations

from pathlib import Path

import pytest

from ttywall.core import screensaver as ss
from ttywall.plugin_api import Screensaver
from ttywall.plugins.base import load_registry
from ttywall.render import extsaver, savers
from ttywall.render.cells import Grid
from ttywall.render.term import ASCII_GLYPHS, LINUX_GLYPHS

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "screensaver-template"


@pytest.fixture(autouse=True)
def clean():
    before = set(savers.EXTERNAL)
    yield
    for style in set(savers.EXTERNAL) - before:
        extsaver.unregister(style)


class Dots(Screensaver):
    api = 1
    name = "dots"

    def start(self, ctx):
        self.ctx, self.n = ctx, 0

    def step(self):
        self.n += 1

    def draw(self, canvas):
        canvas.put(self.n % canvas.w, 0, "*", 7)


def make(cls, glyphs=LINUX_GLYPHS):
    return savers.make(extsaver.register(cls, "test"), 40, 8, glyphs, seed=1, label="secret-name")


def draw(s, top=1):
    g = Grid(40, 10)
    s.draw(g, top)
    return g


def test_example_loads_from_a_plugin_directory():
    load_registry([str(EXAMPLE)])
    assert "x-sparkle" in ss.available() and "x-sparkle" in ss.styles() and ("x-sparkle", "sparkle") in ss.installed()
    s = savers.make("x-sparkle", 40, 8, ASCII_GLYPHS, seed=1)
    for _ in range(5):
        s.step()
    g = draw(s)
    assert any(c != 32 for c in g.cp) and all(c < 127 for c in g.cp)


def test_entry_points(monkeypatch):
    class EP:
        name = "dots"

        def load(self):
            return Dots

    class Broken(EP):
        def load(self):
            raise ImportError("no")

    monkeypatch.setattr(extsaver.importlib.metadata, "entry_points",
                        lambda group: [Broken(), EP()] if group == "ttywall.screensavers" else [])
    extsaver.load_entry_points()
    assert "x-dots" in savers.EXTERNAL


@pytest.mark.parametrize("attrs", [{"api": 2}, {"api": 0}, {"name": "Bad Name"}, {"name": "a" * 30}, {"name": ""}])
def test_refused(attrs):
    cls = type("R", (Dots,), attrs)
    assert extsaver.register(cls, "test") is None
    assert not savers.EXTERNAL


def test_a_saver_is_handed_no_name_or_data():
    s = make(Dots)
    assert set(vars(s.inner.ctx)) == {"cols", "rows", "glyphs", "ascii", "rng", "density", "options"}
    assert s.inner.ctx.options == {}
    assert "secret-name" not in repr(s.inner.ctx)


def test_only_profile_glyphs_and_16_colours_reach_the_screen():
    class Rude(Dots):
        def draw(self, canvas):
            canvas.grid.set(0, 0, "\x1b", 200, 99, True)
            canvas.grid.set(1, 0, "\u30a2", 7)
            canvas.text(2, 0, "a\x07b")

    g = draw(make(Rude))
    assert g.row_text(1).startswith("??a b")
    assert max(g.fg) < 16 and max(g.bg) < 16
    assert g.row_text(0).strip() == "" and g.row_text(9).strip() == ""


def test_a_raising_or_exiting_saver_raises():
    class Boom(Dots):
        def draw(self, canvas):
            raise KeyError("boom")

    class Exit(Dots):
        def step(self):
            raise SystemExit(3)

    with pytest.raises(KeyError):
        draw(make(Boom))
    with pytest.raises(RuntimeError, match="exit"):
        make(Exit).step()


def test_a_saver_that_resizes_its_canvas_raises():
    class Short(Dots):
        def draw(self, canvas):
            del canvas.grid.fg[5:]

    with pytest.raises(ValueError, match="size"):
        draw(make(Short))


def test_three_slow_frames_in_a_row_end_it(monkeypatch):
    now, cost = [0.0], [0.0]

    class Slow(Dots):
        def draw(self, canvas):
            now[0] += cost[0]

    monkeypatch.setattr(extsaver.time, "perf_counter", lambda: now[0])
    s = make(Slow)
    for c in (0.06, 0.06, 0.0, 0.06, 0.06):  # two slow frames, a quick one, two slow ones: still running
        cost[0] = c
        draw(s)
    with pytest.raises(extsaver.SaverTooSlow):
        draw(s)
    s = make(Slow)
    cost[0] = 2.0
    with pytest.raises(extsaver.SaverTooSlow):
        draw(s)


def test_names_in_the_settings_do_not_depend_on_what_is_installed():
    from ttywall.config import ConfigError, build_config

    ok = {"displays": {"desk": {"screensaver": {"style": "x-gone", "playlist": ["x-gone", "rain"]}}}}
    cfg = build_config(ok)
    assert cfg.displays["desk"].screensaver.style == "x-gone"
    assert cfg.displays["desk"].screensaver.playlist == ("x-gone", "rain")
    for bad in ("gone", "x-Bad", "x-"):
        with pytest.raises(ConfigError):
            build_config({"displays": {"desk": {"screensaver": {"style": bad}}}})
    assert "x-gone" not in ss.styles()


def test_random_takes_installed_savers_and_skips_heavy_ones():
    make(Dots)
    make(type("H", (Dots,), {"name": "hot", "heavy": True}))
    assert dict(ss.installed())["x-hot"] == "hot (heavy)"
    picked = {ss.pick(ss.ScreensaverConfig(style="random"), i, savers.heavy_names()) for i in range(100)}
    assert "x-dots" in picked and "x-hot" not in picked
    assert ss.pick(ss.ScreensaverConfig(style="random", playlist=("x-gone", "x-dots")), 5) == "x-dots"


# ---- options (plugin API 1.17) -------------------------------------------------------------------


class Optioned(Dots):
    name = "optioned"
    options_schema = {"type": "object", "properties": {
        "count": {"type": "integer", "default": 2, "minimum": 1, "maximum": 5},
        "glyph": {"type": "string", "enum": ["*", "+"], "default": "*"},
        "fast": {"type": "boolean"}}}


def test_options_reach_the_saver_and_wrong_values_are_left_out():
    style = extsaver.register(Optioned, "test")
    assert ss.option_schemas()[style]["properties"]["count"]["default"] == 2
    values, wrong = ss.option_values(style, {"count": 4, "glyph": "x", "nope": 1, "fast": True})
    assert values == {"count": 4, "glyph": "*", "fast": True} and len(wrong) == 2
    whole = ss.option_values(style, {"count": 3.0})[0]["count"]
    assert whole == 3 and isinstance(whole, int)
    for bad in (True, 2.5, 9, "3", float("nan")):
        assert ss.option_values(style, {"count": bad})[1]
    s = savers.make(style, 40, 8, LINUX_GLYPHS, options=values)
    assert s.inner.ctx.options == values and s.options == values
    assert savers.make(style, 40, 8, LINUX_GLYPHS).inner.ctx.options == {"count": 2, "glyph": "*"}
    extsaver.unregister(style)
    assert style not in ss.option_schemas()


@pytest.mark.parametrize("schema", [
    [], {"type": "array"}, {"properties": {"Bad Name": {"type": "string"}}}, {"properties": {"a": {"type": "object"}}},
    {"properties": {"a": {"type": "string", "pattern": "x"}}}, {"properties": {"a": {"type": "integer", "default": "1"}}},
    {"properties": {"a": {"type": "boolean", "enum": [True]}}}, {"properties": {"a": {"type": "number", "maximum": float("inf")}}},
    {"properties": {"a": {"type": "string", "enum": []}}}, {"properties": {"a": {"type": "number", "minimum": "0"}}},
    {"properties": {f"a{i}": {"type": "boolean"} for i in range(17)}}])
def test_a_wrong_options_schema_refuses_the_saver(schema):
    assert extsaver.register(type("R", (Dots,), {"name": "wrong", "options_schema": schema}), "test") is None
    assert "x-wrong" not in savers.EXTERNAL
