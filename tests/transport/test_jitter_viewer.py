"""Layout jitter (#85) in the viewer registry: off by default, moves the picture one cell with the hour."""
from __future__ import annotations

import dataclasses

from tests.transport.test_viewers import mk, viewer
from ttywall.render.jitter import jitter_offset


def test_viewer_picture_moves_with_the_hour(keys, clock):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], jitter=True)
    seen: list = []
    reg._diff = lambda prev, new, profile: (seen.append(new), b"x")[1]
    v, out = viewer()
    reg.add(v)
    clock.t = 3600.0 * 1000          # hour 1000: offset (0, 0)
    reg.render_pass()
    assert jitter_offset(clock.t) == (0, 0)
    base = seen[-1]
    clock.advance(3600)              # next hour: one cell right
    reg.render_pass()
    moved = seen[-1]
    assert jitter_offset(clock.t) == (1, 0)
    assert moved.get(1, 0) == base.get(0, 0)


def test_off_by_default(keys, clock):
    store, cfg, reg = mk(keys, clock)
    seen: list = []
    reg._diff = lambda prev, new, profile: (seen.append(new), b"x")[1]
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    n = len(seen)
    clock.advance(3600)
    reg.render_pass()
    assert seen[n - 1].get(0, 0) == seen[-1].get(0, 0)
