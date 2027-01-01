"""The household page (#825): what it draws and does not draw. An invented family."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import household_data as D  # noqa: E402
from ttywall.core import householdopts, pagescenes, templates  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render.gfx import household as G  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def words(monkeypatch, **kw) -> str:
    seen: list[str] = []
    real = wx.C.text

    def text(self, x, y, s, *a, **k):
        seen.append(str(s))
        return real(self, x, y, s, *a, **k)

    monkeypatch.setattr(wx.C, "text", text)
    D.picture(**kw)
    return " | ".join(seen)


def test_the_page(monkeypatch):
    out = words(monkeypatch)
    for s in ("Our week", "Put out the", "Blue", "Vegetable lasagne", "Maya cooks", "Dishwasher", "Swimming", "12",
              "18:55", "Rain tomorrow: take a coat", "Collected Thursday"):
        assert s in out, s
    assert "NO ALARMS" not in out.upper()


def test_hidden_draws_no_name_and_no_initial(monkeypatch):
    discs: list = []
    monkeypatch.setattr(G, "_disc", lambda *a, **k: discs.append(a))
    for kw in ({"privacy": "hidden"}, {"view_kw": {"privacy": "hidden"}}):
        out = words(monkeypatch, **kw)
        assert not any(n in out for n in ("Leo", "Nora", "Sam", "Maya", "Grandma", "Swimming"))
        assert "Busy" in out and not discs


def test_a_third_bin_of_one_day_is_named(monkeypatch):
    out = words(monkeypatch, view_kw={"feeds": {"bins": D.events((12, "", "Paper, garden, rubbish"))}})
    assert "Also Grey bin" in out


def test_abnormal_states(monkeypatch):
    out = words(monkeypatch, view_kw={"state": SourceState.STALE}).upper()
    assert "DATA IS STALE" in out
    out = words(monkeypatch, view_kw={"failed": {"bins": "the bin calendar cannot be read"}, "feeds": {"bins": None}},
                companions={"transit": D.transit(state=SourceState.FAILED), "weather": None})
    assert "The bin calendar cannot be read" in out and "No current departures" in out and "take a coat" not in out
    sc = D.scene()
    sc.set_data(None)
    assert sc.model(None, D.NOW)[1] == "source not found"
    sc.render(D.NOW)


@pytest.mark.parametrize("size", [(1280, 720), (480, 270), (1080, 1920), (3840, 2160)])
def test_sizes_with_12h(size):
    assert D.picture(w=size[0], h=size[1], hour_format="12h").size == size


def test_leave_by_skips_what_cannot_be_walked_to():
    bus = D.transit()
    assert G.leave_by(bus, D.NOW, 5)[0] == D.NOW + 15 * 60
    assert G.leave_by(bus, D.NOW, 30) is None and G.leave_by(D.transit(state=SourceState.STALE), D.NOW, 5) is None


def test_options_text_version_and_template():
    o = householdopts.normalise({"source": "home", "privacy": "hidden", "transit": "bus"})
    assert (o["walk"], o["weather"], o["transit"]) == (5, "", "bus")
    for bad in ({}, {"source": "a", "privacy": "all"}, {"source": "a", "walk": -1}):
        with pytest.raises(ValueError):
            householdopts.normalise(bad)
    boxes = pagescenes.text_boxes({"scene": "household", "source": "home", "privacy": "hidden"})
    assert [b["widget"] for b in boxes] == ["home.bins", "home.dinner", "home.turns", "home.events"]
    assert all(b["options"] == {"privacy": "hidden"} for b in boxes)
    doc = templates.instantiate(templates.get("household"), {"household": "home", "transit": "bus"})
    page = doc["pages"]["household-home"]
    assert page["graphics"] == {"scene": "household", "source": "home", "transit": "bus"}
    assert "bus.board" in [b["widget"] for b in page["boxes"]]
