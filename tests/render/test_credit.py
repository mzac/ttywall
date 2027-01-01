"""Credit and licence per source (#805): the box rule, the details view, the page footer."""

from __future__ import annotations

from tests.conftest import FakeClock
from tests.render.test_layout import T0, NodesWidget, check_golden, info
from ttywall.core.credit import Credit, credit_of, CREDIT_MAX
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.plugins._snapshot import parse_snapshot
from ttywall.render import overlays
from ttywall.render.layout import render_page
from ttywall.render.term import XTERM

FACTS = {"credit": "Example Open Data", "licence": "CC BY 4.0", "credit_required": True}


class PrintsIt:
    def __init__(self, options):
        pass

    def render(self, view, canvas, caps):
        canvas.text(0, canvas.h - 1, "Example Open Data")


class Unrelated(NodesWidget):
    shows_credit = False


def store_for(boxes, facts=FACTS, grid=(1, 1)) -> Store:
    s = Store(clock=FakeClock(T0))
    s.pages = {"p": {"grid": {"cols": grid[0], "rows": grid[1]}, "boxes": boxes}}
    w = {"nodes": NodesWidget, "own": PrintsIt, "other": Unrelated}
    s.register_source("od", 30, widgets=w)
    s.publish("od", Snapshot(items=(Item("node1", "node1", Severity.OK),), facts=facts))
    s.tick()
    return s


def draw(s: Store, cols=60, rows=12):
    return render_page(s, "p", cols, rows, XTERM, 0, info(now=s.clock(), page_name="p", page_count=1))


def box(widget="od.nodes", at=(0, 0, 1, 1), **kw):
    return {"widget": widget, "at": list(at), **kw}


def text(g) -> str:
    return "\n".join(g.text_lines())


def test_credit_of_cleans_and_bounds():
    c = credit_of({"credit": "  A\x1b[31m\nB  " + "x" * 200, "licence": 5, "credit_required": 1})
    assert c is not None and c.required and not c.licence
    assert c.text.startswith("A [31m B x") and len(c.text) == CREDIT_MAX
    assert credit_of({}) is None and credit_of({"credit": "  "}) is None and credit_of({"credit": 3}) is None
    assert Credit("X CC BY 4.0", "CC BY 4.0").line == "X CC BY 4.0"
    assert Credit("X", "ODbL 1.0").line == "X, ODbL 1.0"


def test_golden_bottom_line():
    s = store_for([box(at=(0, 0, 1, 1), title="BORDER"), box(at=(1, 0, 1, 1), title="NARROW"),
                   box(at=(0, 1, 1, 1), title="NONE", appearance={"border": "none"}),
                   box("od.own", at=(1, 1, 1, 1), title="OWN")], grid=(2, 2))
    g = draw(s, 80, 16)
    assert text(g).count("Example Open Data") == 4
    check_golden("credit_80x16", g)


def test_too_narrow_drops_the_licence_then_the_line():
    s = store_for([box()])
    assert "Example Open Data, CC BY 4.0" in text(draw(s, 40))
    mid = text(draw(s, 26))
    assert "Example Open Data" in mid and "CC BY" not in mid
    assert "Example" not in text(draw(s, 20))          # never cut: the details view has it


def test_not_required_is_not_printed_but_in_details():
    s = store_for([box()], {**FACTS, "credit_required": False})
    g = draw(s)
    assert "Example" not in text(g)
    lines = overlays.box_lines(s, g.marks[0], None, now=s.clock())
    shown = " ".join(str(x[0] if isinstance(x, tuple) else x) for x in lines)
    assert "Example Open Data" in shown and "CC BY 4.0" in shown


def test_widget_that_shows_no_credited_data():
    s = store_for([box("od.other")])
    g = draw(s)
    assert "Example" not in text(g) and g.marks[0].credits == ()


def test_value_box_carries_the_credit():
    s = store_for([box("value", options={"source": "od", "fact": "n"})], {**FACTS, "n": 4})
    assert "Example Open Data" in text(draw(s))


def test_external_plugin_may_send_booleans():
    assert parse_snapshot({"facts": dict(FACTS)}).facts["credit_required"] is True


def test_page_footer_has_the_credit_first():
    from ttywall.render.gfx import pagekit as P

    class Spy:
        def __init__(self, credit):
            self.credit, self.out = credit, []

        def tw(self, s, *a, **k):
            return len(s)

        def text(self, x, y, s, *a, **k):
            self.out.append(s)

    for credit, note, want in ((Credit("Example", "CC0"), "notes", "Example, CC0  ·  notes"),
                               (Credit("Example"), "data: Example", "data: Example"), (None, "notes", "notes")):
        c = Spy(credit)
        P.footer(c, note)
        assert c.out == [want]


def test_page_scene_redraws_when_the_credit_changes():
    from ttywall.render.gfx import pagekit as P
    from ttywall.render.gfx.quakes import QuakesScene

    class Scene(P.PageScene):
        def model(self, view, t):
            return 1

        def draw(self, c, model):
            P.footer(c, "notes")

    s = store_for([box()])
    scene = Scene(960, 540)
    scene.set_data(s.view("od"))
    a = scene.render(T0).tobytes()
    s.publish("od", Snapshot(facts={**FACTS, "credit": "Another Provider"}))
    scene.set_data(s.view("od"))
    assert scene.render(T0 + 1).tobytes() != a
    assert QuakesScene.credit(QuakesScene.__new__(QuakesScene), s.view("od")) is None


class Picture(NodesWidget):
    def pixel_state(self, view, env, now):
        return "same"

    def render_pixels(self, view, env, w, h, now):
        raise AssertionError("not drawn here")


def test_borderless_pixel_box_gives_up_its_last_row():
    """The interior under a picture must stay blank, or the display never shows the picture (``ViewerRegistry._blank``)."""
    from ttywall.plugins.base import PixelEnv

    def marks(rows, **kw):
        s = store_for([box(**kw)])
        s.register_source("od", 30, widgets={"nodes": Picture})
        g = render_page(s, "p", 60, rows, XTERM, 0, info(now=s.clock(), page_name="p", page_count=1), pixels=PixelEnv())
        (m,), (b,) = g.pixel_marks, g.marks
        assert all(g.row_text(y)[m.x:m.x + m.w].strip() == "" for y in range(m.y, m.y + m.h))
        return g, m, b

    g, m, b = marks(12, appearance={"border": "none"})
    assert m.y + m.h == b.y + b.h - 1 and "Example Open Data, CC BY 4.0" in g.row_text(b.y + b.h - 1)
    g, m, b = marks(12)                                     # with a border the picture keeps the whole interior
    assert (m.y, m.h) == (b.iy, b.ih) and "Example Open Data" in g.row_text(b.y + b.h - 1)
    g, m, b = marks(5, appearance={"border": "none"})       # no row to spare: the picture stays, no credit line
    assert m.h == b.ih == 2 and "Example" not in text(g)


class OwnCredit(Picture):
    pixel_credit = True


def test_a_picture_that_prints_the_credit_is_not_credited_twice():
    """#929: the ``skycast`` pictures name the providers themselves."""
    from ttywall.plugins.base import PixelEnv
    from ttywall.plugins.skycast import SkycastPlugin

    assert all(w.pixel_credit for w in SkycastPlugin.widgets.values() if hasattr(w, "pixel_state"))
    assert [w for w in SkycastPlugin.widgets.values() if hasattr(w, "pixel_state")]
    for border in ({}, {"appearance": {"border": "none"}}):
        s = store_for([box(**border)])
        s.register_source("od", 30, widgets={"nodes": OwnCredit})
        g = render_page(s, "p", 60, 12, XTERM, 0, info(now=s.clock(), page_name="p", page_count=1), pixels=PixelEnv())
        (m,), (b,) = g.pixel_marks, g.marks
        assert "Example" not in text(g) and b.credits and (m.y, m.h) == (b.iy, b.ih)    # no row given up
        assert "Example Open Data" in text(draw(s))      # the text version still says it


def test_a_link_to_the_terms_is_in_the_details_view_only():
    terms = {**FACTS, "licence_url": "https://example.com/terms"}
    s = store_for([box()], terms)
    g = draw(s)
    assert "example.com/terms" not in text(g)
    said = str(overlays.box_lines(s, g.marks[0], None, now=s.clock()))
    assert "https://example.com/terms" in said
    assert credit_of({**FACTS, "licence_url": "javascript:x"}).url == ""
