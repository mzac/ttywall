from __future__ import annotations

import pytest


class FakeClock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(autouse=True)
def _radar_tests_default_to_phosphor(monkeypatch):
    """The radar scene's default look is ``atc`` (no sweep). The radar tests written before the looks existed
    exercise the sweep and the phosphor ramp, so a scene built there without ``look=`` is a phosphor one; tests of the
    atc and tracker looks pass ``look=`` explicitly (tests/render/gfx/test_looks.py)."""
    try:
        from ttywall.render.gfx import radar
    except ImportError:      # no Pillow
        return
    init = radar.RadarScene.__init__

    def phosphor_init(self, *a, **kw):
        kw.setdefault("look", "phosphor")
        init(self, *a, **kw)

    monkeypatch.setattr(radar.RadarScene, "__init__", phosphor_init)
