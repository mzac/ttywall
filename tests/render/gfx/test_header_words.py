"""The header of a page whose source failed or is missing says why, not "Stale" (#929, style guide "States")."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import observatory_data as OD  # noqa: E402
from tests.render.gfx import quakes_data as QD  # noqa: E402
from tests.render.gfx import tonight_data as TD  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import pagekit as P  # noqa: E402

FAILED, STALE = SourceState.FAILED, SourceState.STALE


def header(monkeypatch, page: str, view, t: float) -> dict:
    seen: list[dict] = []
    real = P.header
    monkeypatch.setattr(P, "header", lambda *a, **k: (seen.append(k), real(*a, **k))[1])
    scene = make_scene(page, 960, 540, fmt="rgb565", source="x")
    scene.set_data(view)
    scene.render(t)
    return seen[-1]


@pytest.mark.parametrize("view,word", [
    (None, "source not found"),
    (OD.view(status=FAILED), "source cannot be read"),
    (OD.view(status=SourceState.AUTH_FAILED), "sign-in failed"),
    (OD.view(status=STALE), "data is stale"),
])
def test_observatory(monkeypatch, view, word):
    k = header(monkeypatch, "observatory", view, OD.NOW)
    assert not k["live"] and k["live_word"] == word and k["quiet"] == "alarms unknown" and not k["alarms"]


def test_observatory_live(monkeypatch):
    k = header(monkeypatch, "observatory", OD.view(), OD.NOW)
    assert k["live"] and not k["live_word"] and k["quiet"] == "no alarms"


@pytest.mark.parametrize("view,word", [
    (None, "source not found"),
    (TD.view(facts={}, state=FAILED, error="timeout"), "source cannot be read"),
    (TD.view(facts={}, state=FAILED, error="set the 'location' secret"), "no position set"),
    (TD.view(facts={"night_start": TD.NOW}), "not a sky source"),
    (TD.view(state=FAILED), "source cannot be read"),       # tonight's times still hold: the page stays
    (TD.view(state=STALE), "data is stale"),
    (TD.view(), ""),
])
def test_tonight(monkeypatch, view, word):
    k = header(monkeypatch, "tonight", view, TD.NOW)
    assert k["live_word"] == word and k["live"] == (not word)
    if view is None or "dark_kind" not in view.facts:
        assert k["quiet"] == "alarms unknown"


@pytest.mark.parametrize("view,word", [
    (None, "source not found"),
    (QD.view(state=FAILED), "the earthquake feed cannot be read"),
    (QD.view(state=STALE), "data is stale"),
    (QD.view(), ""),
])
def test_quakes(monkeypatch, view, word):
    k = header(monkeypatch, "quakes", view, QD.NOW)
    assert k["live_word"] == word and k["live"] == (not word)


def test_quakes_notice_is_not_cut():
    """Every reason fits whole in the notice on the map (640 wide at size 30)."""
    c = P.canvas(1920, 1080, 1.0)
    for reason in ("The earthquake feed cannot be read", "The feed refused the request",
                   "No earthquake data from this source"):
        assert P.fit(c, reason, 30, 640, True) == reason
