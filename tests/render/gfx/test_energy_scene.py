"""The energy page (#743): the model read from the source's view, the page scene and the box picture at several sizes,
and the states (outage, parts a source does not have, no current data). Synthetic data only."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.energy_data import NOW, OUTAGE_NOW, outage_view, view  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, SourceState  # noqa: E402
from ttywall.render import energymodel as EM  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.energy import _alarms, box_picture  # noqa: E402

PARTS = [dict(parts="pgl", counters="pl", kind="enphase"), dict(parts="pbl", counters=""), dict(parts="gbl"),
         dict(parts="g", counters="", kind="shelly_em", yesterday=False), dict(parts="p", counters="p"),
         dict(factor=30), dict(factor=0.05)]


def scene(v, w=1280, h=720, **kw):
    s = make_scene("energy", w, h, fmt="rgb565", source="solar1", **kw)
    s.set_data(v)
    return s


def test_model_and_flows():
    m = EM.read(view(), NOW)
    assert not m.state and m.clock == "13:25" and m.kind == "fronius" and EM.scale(m) == 20 and EM.scale(m, 8) == 8
    flows = {(f.a, f.b): round(f.kw, 2) for f in EM.flows(m.now)}
    assert flows == {("pv", "house"): round(m.now.load, 2), ("pv", "bat"): 1.5,
                     ("pv", "grid"): round(-m.now.grid, 2)}
    assert m.day.peak_pv[1] == "13:00" and m.day.peak_load[1] == "07:05" and m.day.yesterday
    assert not _alarms(m)
    hash(m)


def test_outage():
    m = EM.read(outage_view(), OUTAGE_NOW)
    assert m.now.outage and m.now.since == "19:05" and m.now.why == "grid voltage 0 V" and m.day.outages
    assert [(f.a, f.b) for f in EM.flows(m.now)] == [("bat", "house")]
    assert [a[0] for a in _alarms(m)] == ["crit", "warn"]


def test_missing_parts_are_left_out():
    m = EM.read(view(parts="pl", counters=""), NOW)
    assert not m.now.has_grid and not m.now.has_bat and m.today.empty
    assert [(f.a, f.b) for f in EM.flows(m.now)] == [("pv", "house")]
    m = EM.read(view(parts="g", counters=""), NOW)
    assert m.now.has_grid and not m.now.has_pv and not m.now.has_load and not EM.flows(m.now)


@pytest.mark.parametrize("state", [SourceState.STALE, SourceState.FAILED, SourceState.AUTH_FAILED])
def test_no_current_values_of_a_source_that_is_not_current(state):
    m = EM.read(view(state=state), NOW)
    assert m.state and m.now.pv is None and m.today.empty and not EM.flows(m.now) and m.day.pv
    scene(view(state=state)).render(NOW)
    box_picture(m, 640, 360)


def test_wrong_source_and_an_energy_source_without_values():
    assert EM.read(None, NOW).state == "source not found"
    other = replace(view(), facts={"departures": 3}, series={}, items=())
    assert EM.read(other, NOW).state == "not an energy source"
    down = replace(view(), facts={"has_data": 0},
                   items=(Item("data", "Energy", Severity.UNKNOWN, "source 'ha1' is failed\n(last update 3 min ago)"),))
    m = EM.read(down, NOW)
    assert m.state == "no current data" and m.reason == "source 'ha1' is failed (last update 3 min ago)"


def test_scene_draws_again_only_when_the_picture_changes():
    s = scene(view())
    a = s.render(NOW)
    assert a.size == (1280, 720) and a.mode == "RGB" and s.render(NOW + 2) is a and s.builds == 1
    b = s.render(NOW + 60)
    assert s.builds == 2 and ImageChops.difference(a, b).getbbox()


@pytest.mark.parametrize("size", [(1920, 1080), (800, 480)])
@pytest.mark.parametrize("parts", PARTS, ids=range(len(PARTS)))
def test_any_installation(parts, size, caplog):
    assert scene(view(**parts), *size, title="T" * 40).render(NOW).size == size
    assert "failed" not in caplog.text


@pytest.mark.parametrize("size", [(1920, 1080), (960, 540), (480, 270), (360, 200), (1200, 400), (500, 700), (40, 20)])
def test_box_at_any_size(size):
    for m in (EM.read(view(), NOW), EM.read(outage_view(), OUTAGE_NOW), EM.read(None, NOW),
              EM.read(view(parts="g", counters=""), NOW)):
        assert box_picture(m, *size).size == size
