"""The Prayer times page (#814) in the viewer registry and on text displays. Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import prayer_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.prayer import PrayerPlugin  # noqa: E402
from ttywall.render.gfx.prayer import PrayerScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "prayer", "source": "prayers"}


def cfg(g=None, mode="graphics", time_format="24h"):
    return build_config({
        "general": {"timezone": "UTC", "time_format": time_format},
        "plugins": [{"id": "prayers", "type": "prayer", "timezone": "UTC"}],
        "pages": {"text": {"boxes": []}, "pray": {"boxes": [], "graphics": {**PAGE, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "pray"], "mode": mode}},
    })


def publish(store, **extra):
    store.register_source("prayers", 3600.0, PrayerPlugin.widgets)
    store.publish("prayers", Snapshot(facts=D.facts(**extra)))


@pytest.mark.parametrize("options,server,source,expect", [
    ({}, "12h", "", "12h"), ({}, "12h", "24h", "24h"), ({}, "24h", "12h", "12h"),
    ({"hour_format": "24h"}, "24h", "12h", "24h")])
def test_the_clock_of_page_source_and_server(options, server, source, expect):
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg(options, time_format=server))
    publish(r.store, time_format=source)
    r.reg.add(r.v)
    r.go("pray")
    sc = r.pumps[0].scene
    assert isinstance(sc, PrayerScene)
    assert sc.model(sc._view, clock())[0].hour_format == expect


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "pray", cols, rows, LINUX_BLOCKS, 0, info(page_name="pray")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "Maghrib" in out and "Muslim World League" in out
    path = GOLDEN / f"prayer_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")
