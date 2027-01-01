"""The ships page (#789) in the viewer registry and on text displays. Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import ships_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins import _adsb  # noqa: E402
from ttywall.plugins.ais import AisPlugin  # noqa: E402
from ttywall.render.gfx.ships import ShipsScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "ships", "source": "ais", "title": "Greyholm Harbour", "map": "coarse"}


def cfg(mode="graphics"):
    return build_config({
        "general": {"timezone": "UTC"},
        "plugins": [{"id": "ais", "type": "ais", "url": "http://192.0.2.10:8100"}],
        "pages": {"text": {"boxes": []}, "ships": {"boxes": [], "graphics": PAGE}},
        "displays": {"d1": {"pages": ["text", "ships"], "mode": mode}},
    })


def publish(store):
    view = D.view()
    store.register_source("ais", 3600.0, AisPlugin.widgets)
    store.publish("ais", Snapshot(items=view.items, facts=view.facts))


def test_the_page_reaches_the_scene_with_the_observer_from_memory():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg())
    publish(r.store)
    r.reg.add(r.v)
    home = (0.00123, 0.00456)  # unlike any option default, so the key check means something
    _adsb.remember_home("ais", home)
    try:
        r.go("ships")
        sc = r.pumps[0].scene
        assert isinstance(sc, ShipsScene) and sc.home == home
        m, _ = sc.model(sc._view, clock())
        assert m.live and len(m.under) == 11
        assert r.v.gfx_key[:3] == ("page", "ships", "ais")
        assert "0.00123" not in repr(r.v.gfx_key) and "0.00456" not in repr(r.v.gfx_key)
    finally:
        _adsb.remember_home("ais", None)


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg("text").pages
    out = "\n".join(render_page(store, "ships", cols, rows, LINUX_BLOCKS, 0, info(page_name="ships")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "SAND MARTIN" in out and "DEP" in out
    path = GOLDEN / f"ships_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")
