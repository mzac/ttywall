"""The Bike share page (#821) in the viewer registry and on text displays. Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import bikeshare_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.bikeshare import BikesharePlugin  # noqa: E402
from ttywall.render.gfx.bikeshare import BikeshareScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "bikeshare", "source": "bikes"}


def cfg(mode="graphics"):
    return build_config({
        "general": {"timezone": "UTC"},
        "plugins": [{"id": "bikes", "type": "bikeshare", "feed": "https://example.com/gbfs.json"}],
        "pages": {"text": {"boxes": []}, "bike": {"boxes": [], "graphics": PAGE}},
        "displays": {"d1": {"pages": ["text", "bike"], "mode": mode}},
    })


def publish(store):
    store.register_source("bikes", 3600.0, BikesharePlugin.widgets)
    store.publish("bikes", Snapshot(facts=D.facts()))


def test_graphics_display_gets_the_page():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg())
    publish(r.store)
    r.reg.add(r.v)
    r.go("bike")
    assert isinstance(r.pumps[0].scene, BikeshareScene)


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg("text").pages
    out = "\n".join(render_page(store, "bike", cols, rows, LINUX_BLOCKS, 0, info(page_name="bike")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "Market Square" in out and "No bikes" in out
    path = GOLDEN / f"bikeshare_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")
