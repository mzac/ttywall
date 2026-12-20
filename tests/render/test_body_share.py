"""The page body is drawn once per render pass for displays that differ only in header/footer (#543)."""
from __future__ import annotations

import time

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, info, mk_store
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS, XTERM


def _same(a, b) -> bool:
    return a == b and [m.title for m in a.marks] == [m.title for m in b.marks]


@pytest.mark.parametrize("profile", [LINUX_BLOCKS, XTERM])
def test_shared_body_is_identical(profile):
    s = mk_store(FakeClock(T0))
    bodies: dict = {}
    for did in ("desk-1", "desk-2", "desk-3"):
        i = info(now=s.clock(), display_id=did, connected_since=T0 - 5 * len(did))
        plain = render_page(s, "overview", 240, 67, profile, 0, i)
        shared = render_page(s, "overview", 240, 67, profile, 0, i, bodies=bodies)
        assert _same(plain, shared)
    assert len(bodies) == 1  # one body for three displays


def test_banner_height_does_not_share_a_body():
    s = mk_store(FakeClock(T0))
    bodies: dict = {}
    render_page(s, "overview", 80, 24, LINUX_BLOCKS, 0, info(now=s.clock()), bodies=bodies)
    render_page(s, "second", 80, 24, LINUX_BLOCKS, 0, info(now=s.clock()), bodies=bodies)
    assert len(bodies) == 2


def test_body_share_saves_cpu():
    s = mk_store(FakeClock(T0))
    infos = [info(now=s.clock(), display_id=f"d{n}") for n in range(8)]

    def run(share: bool) -> float:
        best = 1e9
        for _ in range(3):
            t = time.perf_counter()
            bodies = {} if share else None
            for i in infos:
                render_page(s, "overview", 240, 67, LINUX_BLOCKS, 0, i, bodies=bodies)
            best = min(best, time.perf_counter() - t)
        return best

    off, on = run(False), run(True)
    print(f"8 displays, 240x67: {off * 1000:.1f} ms unshared, {on * 1000:.1f} ms shared")
    assert on < off * 0.5
