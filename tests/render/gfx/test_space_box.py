"""The picture of the ``hazards.space`` box (#898), over synthetic space weather."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import space_data as D  # noqa: E402
from ttywall.core.state import Item, Severity, SourceState  # noqa: E402
from ttywall.plugins.base import PixelEnv, validate_options  # noqa: E402
from ttywall.plugins.hazards import HazardsPlugin  # noqa: E402
from ttywall.render import spacemodel as SM  # noqa: E402
from ttywall.render.gfx import spacebox as G  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

ENV = PixelEnv(source="hazards")


def widget(**options):
    return HazardsPlugin.widgets["space"](options)


def picture(size, view=None, **options):
    w, view = widget(**options), view or D.view()
    assert w.pixel_state(view, ENV, D.NOW) is not None
    img = w.render_pixels(view, ENV, *size, D.NOW)
    assert img.size == size and img.mode == "RGB"
    return img


def words(monkeypatch, size=(620, 220), view=None):
    seen = []
    real = wx.C.text

    def spy(self, x, y, s, *args, **kw):
        seen.append(s)
        return real(self, x, y, s, *args, **kw)

    monkeypatch.setattr(wx.C, "text", spy)
    picture(size, view)
    return seen


def has(img, colour):
    """A few pixels of ``colour``, give or take the resampling."""
    return sum(n for n, c in img.getcolors(1 << 20) if max(abs(a - b) for a, b in zip(c, colour)) <= 8) >= 8


def test_options():
    w = HazardsPlugin.widgets["space"]
    schema = w.options_schema["properties"]["pixels"]
    assert schema["enum"] == ["auto", "off"] and schema["default"] == "auto"
    assert widget().pixels == "auto" and widget(pixels="off").pixels == widget(pixels=False).pixels == "off"
    assert widget(pixels="off").pixel_state(D.view(), ENV, D.NOW) is None
    validate_options(HazardsPlugin, {"id": "h", "type": "hazards"})


def test_the_model():
    m = SM.model(D.view(), D.NOW)
    assert m.kp == 5.33 and [(s.letter, s.level, s.text) for s in m.scales] == [
        ("G", 1, "minor"), ("R", 1, "minor"), ("S", 0, "none")]
    assert [a.age for a in m.alerts[:3]] == ["12m", "55m", "2h"] and m.more == 0 and not m.reason
    assert SM.model(D.view(alerts=2, facts={"alerts": 11}), D.NOW).more == 9
    assert SM.model(D.view(kp=None, g=None, r=None, s=None), D.NOW) is None     # alerts alone: the text says "no data"


@pytest.mark.parametrize("title,short", [
    ("WATCH: Geomagnetic Storm Category G1 Predicted", ("Watch", "Storm G1 predicted")),
    ("EXTENDED WARNING: Geomagnetic K-index of 4 expected", ("Extended", "K-index 4 expected")),
    ("CONTINUED ALERT: Electron 2MeV Integral Flux exceeded 1,000pfu", ("Continued", "Electron 2MeV flux over 1,000pfu")),
    ("SUMMARY: X-ray Event exceeded M5", ("Summary", "X-ray Event over M5")),
    ("ALTK05", ("", "ALTK05")),
])
def test_shortened_titles(title, short):
    assert SM.shorten(title) == short


def test_redraws_only_when_something_visible_changes():
    w = widget()
    first = w.pixel_state(D.view(), ENV, D.NOW)
    assert w.pixel_state(D.view(now=D.NOW + 20), ENV, D.NOW + 20) == first and hash(first)
    assert w.pixel_state(D.view(), ENV, D.NOW + 60) != first                    # an age moved
    assert w.pixel_state(D.view(kp=6.0), ENV, D.NOW) != first


@pytest.mark.parametrize("size", [(620, 220), (620, 440), (1900, 220), (400, 500), (384, 144), (1, 1)])
def test_sizes(size):
    picture(size)
    picture(size, D.view(state=SourceState.FAILED))
    picture(size, D.view(kp=None, g=None, r=0, s=None, alerts=0, facts={}))


def test_words_on_the_owner_s_box(monkeypatch):
    seen = words(monkeypatch)
    for s in ("5.3", "G1 storm", "G1", "R1", "S0", "Minor", "None", "radio", "Warning", "K-index 6 expected", "K-index 5",
              G.CREDIT):
        assert s in seen
    assert "+5 more" in seen                                                  # three lines on this box


def test_a_wide_box_has_two_columns_of_alerts(monkeypatch):
    seen = words(monkeypatch, (1900, 220))
    assert "+2 more" in seen and "Electron 2MeV flux over 1,000pfu" in seen


def test_double_height_and_full_width_show_every_alert(monkeypatch):
    for size in ((620, 440), (1900, 440)):
        seen = words(monkeypatch, size)
        assert "Sudden impulse" in seen and not any(s.endswith(" more") for s in seen)


@pytest.mark.parametrize("kp,word", [(0.33, "Quiet"), (2.67, "Unsettled"), (4.0, "Active"), (4.67, "G1 storm"),
                                     (9.0, "G5 storm")])
def test_the_word(monkeypatch, kp, word):
    assert word in words(monkeypatch, view=D.view(kp=kp, alerts=0))


def test_missing_values_say_so(monkeypatch):
    broken = Item("kp/error", "Kp index (SWPC)", Severity.UNKNOWN, "could not be fetched", labels={"kind": "error"})
    seen = words(monkeypatch, view=D.view(kp=None, s=None, alerts=0, facts={}, extra=[broken]))
    for s in ("could not be read", "S–", "no value", "SWPC alerts are not shown"):
        assert s in seen
    assert "no recent SWPC alerts" in words(monkeypatch, view=D.view(alerts=0))
    error = Item("alerts/error", "SWPC alerts", Severity.UNKNOWN, "could not be read", labels={"kind": "error"})
    assert "SWPC alerts could not be read" in words(monkeypatch, view=D.view(alerts=0, facts={}, extra=[error]))


@pytest.mark.parametrize("state", [SourceState.STALE, SourceState.FAILED, SourceState.AUTH_FAILED])
def test_old_levels_are_not_shown_as_in_force(monkeypatch, state):
    seen = words(monkeypatch, view=D.view(state))
    assert "No current space weather" in seen and "G1" not in seen


@pytest.mark.parametrize("size", [(620, 220), (400, 500)])
def test_alarm_colours_only_with_a_severity(size):
    quiet = picture(size, D.view(kp=2.0, g=0, r=0))
    calm = picture(size, D.view())                       # a G1 storm, no threshold set
    for img in (quiet, calm):
        assert not has(img, wx.CRIT)
    warned = picture(size, D.view(severity={"kp": Severity.WARN, "G": Severity.CRIT}))
    assert has(warned, wx.CRIT) and has(warned, wx.AMBER)
