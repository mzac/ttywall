"""Incident history (core/timeline.py) and the core ``timeline`` widget (#133)."""

from __future__ import annotations

import json

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info
from ttywall.core import timeline as TL
from ttywall.core.pageoptions import check_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import timelinewidget as TW
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM_ASCII

H = 3600.0


def pub(s, sid, sev, key="x"):
    s.publish(sid, Snapshot(items=(Item(key, key, sev, "d"),)))
    s.tick()


def mk_store() -> Store:
    """node1 ok except a crit hour and a warn hour; net always ok; dns stale at the end. History of 24 h."""
    clk = FakeClock(T0 - 24 * H)
    s = Store(clock=clk)
    for sid in ("k8s", "net", "dns"):
        s.register_source(sid, 7200, widgets={})
    for step in range(24 * 4):  # every 15 minutes
        t = step * 900
        sev = Severity.OK
        if 5 * H <= t < 6 * H:
            sev = Severity.CRIT
        if 12 * H <= t < 13 * H:
            sev = Severity.WARN
        pub(s, "k8s", sev)
        pub(s, "net", Severity.OK)
        if t < 22 * H:
            pub(s, "dns", Severity.OK)
        clk.advance(900)
    s.tick()
    return s


def test_transitions_only_and_uptime():
    s = mk_store()
    segs = s.timeline.segments("k8s", T0 - 24 * H, T0)
    assert [lv for _, _, lv in segs] == [TL.CRIT, TL.WARN]
    assert s.timeline.segments("net", T0 - 24 * H, T0) == []
    up = s.timeline.uptime("k8s", 24 * H, T0)
    assert 95.0 < up < 96.0  # one crit hour of 24 (warn does not count)
    assert s.timeline.uptime("k8s", 24 * H, T0, strict=True) < 92
    assert s.timeline.uptime("net", 24 * H, T0) == 100.0
    assert s.view("k8s").facts["uptime_24h"] == up
    assert s.view("net").facts["uptime_7d"] == 100.0


def test_stale_source_counts_as_down():
    s = mk_store()
    s.clock.advance(8 * H)
    s.tick()
    assert s.timeline.segments("dns", T0, T0 + 9 * H)[-1][2] == TL.STALE


def test_bounded():
    t = TL.Timeline()
    t.observe("old", TL.WARN, 0.0)
    t.observe("old", 0, 10.0)
    t.observe("old", TL.WARN, TL.RETENTION + 100)
    assert all(seg[0] > 10 for seg in t._src["old"].segs)
    for i in range(1000):
        t.observe("a", TL.CRIT if i % 2 == 0 else 0, 1000.0 + i)
    assert len(t._src["a"].segs) <= TL.MAX_SEGMENTS
    for i in range(TL.MAX_SOURCES + 20):
        t.observe(f"s{i}", 0, 5.0)
    assert len(t.sources()) <= TL.MAX_SOURCES


def test_survives_restart_through_runtime_state(tmp_path):
    clk = FakeClock(T0)
    p = tmp_path / "state.json"
    s = Store(path=p, clock=clk)
    s.register_source("a", 60, widgets={})
    pub(s, "a", Severity.CRIT)
    clk.advance(120)
    pub(s, "a", Severity.OK)
    clk.advance(60)
    pub(s, "a", Severity.CRIT)
    s.save()
    doc = json.loads(p.read_text())
    assert doc["timeline"]["sources"]["a"]["segs"][0][1] is not None
    assert "titles" not in json.dumps(doc["timeline"])
    s2 = Store(path=p, clock=FakeClock(T0 + 200))  # quick restart: the open incident continues
    assert s2.timeline.segments("a", T0, T0 + 200)[-1][1] == T0 + 200
    s3 = Store(path=p, clock=FakeClock(T0 + 4 * H))  # long gap: closed where it was last seen
    segs = s3.timeline.segments("a", T0, T0 + 4 * H)
    assert segs[-1][1] < T0 + 1000


def test_open_incident_is_saved_regularly_so_a_crash_keeps_it(tmp_path):
    """Nothing changes for an hour while a source is critical; a crash then a quick restart keeps the incident open."""
    clk = FakeClock(T0)
    p = tmp_path / "state.json"
    s = Store(path=p, clock=clk)
    s.register_source("a", 3600, widgets={})
    pub(s, "a", Severity.CRIT)
    for _ in range(60):
        clk.advance(60)
        s.tick()
    s2 = Store(path=p, clock=FakeClock(clk() + 60))  # no final save: a crash
    seg = s2.timeline.segments("a", T0, clk() + 60)[-1]
    assert seg[2] == TL.CRIT and seg[1] == clk() + 60


def test_trimmed_history_is_not_counted_as_up():
    t = TL.Timeline()
    t.observe("a", 0, 0.0)
    for i in range(2 * TL.MAX_SEGMENTS + 10):
        t.observe("a", TL.CRIT if i % 2 == 0 else 0, 1000.0 + 10 * i)
    now = 1000.0 + 10 * (2 * TL.MAX_SEGMENTS + 10)
    assert t.first_seen("a") > 1000.0
    assert t.uptime("a", 86400, now) < 60  # flapping half the time: about 50 %, not 99 %


def test_bad_saved_history_is_ignored():
    t = TL.Timeline()
    t.load({"seen": "x", "sources": {"a": {"first": 1, "segs": [[1, 2, 9], "junk", [1, None, 2]]}, "b": 3}}, 100.0)
    assert t.sources() == ["a"] and len(t._src["a"].segs) == 1


def draw(store, options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    TW.draw_timeline(Canvas(g, glyphs=profile.glyphs), store, options)
    return g, g.text_lines()


def test_rows_header_uptime_and_colours():
    s = mk_store()
    g, lines = draw(s, {}, 60, 5)
    assert "-24h" in lines[0] and "now" in lines[0]
    assert lines[1].startswith("K8S") and lines[1].rstrip().endswith("95.8%")
    assert lines[2].startswith("NET") and lines[2].rstrip().endswith("100%")
    bar = lines[1]
    assert "\u2588" in bar and "\u2592" in bar
    assert g.fg[bar.index("\u2588") + 60] == W.C_RED
    assert g.fg[bar.index("\u2592") + 60] == W.C_AMBER


def test_ascii_profile_has_no_unicode():
    s = mk_store()
    _, lines = draw(s, {}, 60, 5, XTERM_ASCII)
    assert all(ch < "\x7f" for line in lines for ch in line)
    assert "#" in lines[1] and ":" in lines[1]


def test_options_hours_sources_hide_ok_and_overflow():
    s = mk_store()
    _, lines = draw(s, {"hours": 2, "sources": [{"source": "net", "label": "WAN"}]}, 50, 4)
    assert "-2h" in lines[0] and lines[1].startswith("WAN")
    _, lines = draw(s, {"hide_ok": True}, 50, 6)
    assert lines[1].startswith("K8S") and not lines[3].strip() or "DNS" in lines[2]
    _, lines = draw(s, {}, 50, 3)
    assert "+2 more" in lines[2]
    _, lines = draw(s, {"sources": []}, 50, 4)
    assert "no history" in lines[0] or lines[0].strip() == ""


def test_empty_and_tiny_never_crash():
    empty = Store(clock=FakeClock(T0))
    assert "no history" in draw(empty, {}, 30, 3)[1][0]
    s = mk_store()
    for w, h in [(1, 1), (3, 1), (8, 2), (10, 3), (20, 1)]:
        draw(s, {}, w, h)
        draw(s, {"hours": 168, "uptime": False}, w, h)


def test_options_are_checked():
    def page(**o):
        return {"p": {"boxes": [{"widget": "timeline", "at": [0, 0, 12, 4], "options": o}]}}

    assert check_pages(page(hours=6, strict=True, sources=["a"]), {}) == []
    assert "hours" in check_pages(page(hours=500), {})[0]
    assert "unknown option" in check_pages(page(colour="red"), {})[0]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden(cols, rows):
    s = mk_store()
    n = rows - 2
    s.pages = {"tl": {"title": "Timeline", "grid": {"cols": 12, "rows": n},
                      "boxes": [{"widget": "timeline", "at": [0, 0, 12, n]}]}}
    g = render_page(s, "tl", cols, rows, LINUX_BLOCKS, 0, info(page_name="tl", page_count=1, now=s.clock()))
    check_golden(f"timeline_{cols}x{rows}", g)


def test_linux_profile_uses_stock_glyphs():
    s = mk_store()
    _, lines = draw(s, {}, 60, 5, LINUX)
    assert "\u2593" not in "".join(lines)


def test_half_blocks_mark_where_an_incident_starts_inside_a_cell():
    s = mk_store()
    # 16 cells of 15 minutes for 4 h; a crit of 17.5 minutes from a cell boundary ends in the first half of a cell
    clk = s.clock
    s.publish("net", Snapshot(items=(Item("x", "x", Severity.CRIT, "d"),)))
    s.tick()
    clk.advance(1050)
    s.publish("net", Snapshot(items=(Item("x", "x", Severity.OK, "d"),)))
    s.tick()
    clk.advance(2550)
    opts = {"hours": 4, "uptime": False, "sources": ["net"]}
    g, lines = draw(s, opts, 20, 1)
    bar = lines[0][4:]
    assert bar[12] == "\u2588" and bar[13] == "\u258c" and bar[14] == "\u2500", bar
    assert g.fg[4 + 13] == W.C_RED
    # no half blocks on the stock console font: whole cells only
    _, lines = draw(s, opts, 20, 1, LINUX)
    assert lines[0][4 + 13] == "\u2588" and "\u258c" not in lines[0]


def test_target_colours_the_uptime():
    s = mk_store()
    g, lines = draw(s, {"target": 95}, 60, 5)
    assert g.fg[60 + 59] == W.C_LIGHTGREEN  # 95.8 >= 95
    g, lines = draw(s, {"target": 99.9}, 60, 5)
    assert g.fg[60 + 59] == W.C_RED


def draw_sla(store, options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    TW.draw_sla(Canvas(g, glyphs=profile.glyphs), store, options)
    return g, g.text_lines()


def test_sla_tiles_against_the_target():
    s = mk_store()
    g, lines = draw_sla(s, {"window": "24h", "target": 99, "size": "small"}, 60, 8)
    text = "\n".join(lines)
    assert "K8S 24h (SLA 99%)" in text and "95.8%" in text and "100%" in text
    y = next(i for i, ln in enumerate(lines) if "95.8%" in ln)
    x = lines[y].index("95.8%")
    assert g.fg[y * 60 + x] == W.C_RED
    _, lines = draw_sla(s, {"sources": ["net"]}, 40, 6)
    assert "NET 30d (SLA 99.9%)" in lines[0]
    _, lines = draw_sla(s, {}, 30, 2)  # too small for tiles: one line per source
    assert lines[0].startswith("K8S") and lines[0].rstrip().endswith("95.8%") and "+2 more" in lines[1]
    _, lines = draw_sla(s, {"sources": ["nope"]}, 30, 3)
    assert "--" in "".join(lines)
    assert "no history" in draw_sla(Store(clock=FakeClock(T0)), {}, 30, 3)[1][0]
    for w, h in [(1, 1), (3, 1), (8, 2), (22, 3), (40, 8)]:
        draw_sla(s, {}, w, h, XTERM_ASCII)


def test_sla_options_are_checked():
    def page(**o):
        return {"p": {"boxes": [{"widget": "sla", "at": [0, 0, 12, 4], "options": o}]}}

    assert check_pages(page(window="7d", target=99.5, strict=True, sources=["a"], size="big"), {}) == []
    assert check_pages(page(window="1y"), {})
    assert check_pages(page(target=101), {})


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_sla_golden(cols, rows):
    s = mk_store()
    n = rows - 2
    s.pages = {"sl": {"title": "SLA", "grid": {"cols": 12, "rows": n},
                      "boxes": [{"widget": "sla", "at": [0, 0, 12, n], "options": {"window": "24h", "target": 99}}]}}
    g = render_page(s, "sl", cols, rows, LINUX_BLOCKS, 0, info(page_name="sl", page_count=1, now=s.clock()))
    check_golden(f"sla_{cols}x{rows}", g)


def test_object_rows_and_history_persist(tmp_path):
    clk = FakeClock(T0 - 4 * H)
    p = tmp_path / "state.json"
    s = Store(path=p, clock=clk)
    s.register_source("k8s", 7200, widgets={})

    def two(a, b):
        s.publish("k8s", Snapshot(items=(Item("pod-a", "pod-a", a, "d"), Item("pod-b", "pod-b", b, "d"))))
        s.tick()

    two(Severity.OK, Severity.OK)
    assert TL.objects_of(s.object_timeline, "k8s") == []  # only objects that had a problem are tracked
    clk.advance(H)
    two(Severity.CRIT, Severity.OK)
    clk.advance(H)
    two(Severity.OK, Severity.WARN)
    clk.advance(2 * H)
    s.tick()
    assert sorted(TL.objects_of(s.object_timeline, "k8s")) == ["pod-a", "pod-b"]
    _, lines = draw(s, {"objects": True, "hours": 6}, 50, 5)
    text = "\n".join(lines)
    assert "pod-a" in text and "pod-b" in text and text.index("pod-a") < text.index("pod-b")  # crit first
    _, lines = draw(s, {"objects": True, "hours": 6}, 40, 8, XTERM_ASCII)
    assert any("pod-a" in ln for ln in lines)
    s.save()
    s2 = Store(path=p, clock=FakeClock(T0 + 60))
    assert len(s2.object_timeline.segments(TL.object_key("k8s", "pod-a"), T0 - 6 * H, T0)) == 1
    assert check_pages({"pages": {"p": {"layout": [{"widget": "timeline", "x": 0, "y": 0, "w": 40, "h": 8,
                                                     "options": {"objects": True}}]}}}, {}) == []
    _, lines = draw(Store(clock=FakeClock(T0)), {"objects": True}, 40, 4)
    assert "no incidents" in lines[0]


def test_saves_on_transitions_only_and_gone_objects_age_out(tmp_path, monkeypatch):
    clk = FakeClock(T0)
    s = Store(path=tmp_path / "state.json", clock=clk)
    s.register_source("k8s", 7200, widgets={})
    long_key = "p" * (TL.MAX_OBJECT_KEY + 1)
    s.publish("k8s", Snapshot(items=(Item("pod-a", "pod-a", Severity.CRIT, "d"), Item(long_key, "long", Severity.CRIT, "d"))))
    s.tick()
    assert TL.objects_of(s.object_timeline, "k8s") == ["pod-a"]  # a key that would not survive a save is not tracked
    clk.advance(60)
    s.publish("k8s", Snapshot(items=()))  # pod-a is gone: its problem ended
    s.tick()
    saves = []
    monkeypatch.setattr(s, "save", lambda: saves.append(1))
    for _ in range(5):  # nothing changes: no save every tick
        clk.advance(1)
        s.tick()
    assert saves == []
    clk.advance(TL.RETENTION + 60)
    s.tick()
    assert TL.objects_of(s.object_timeline, "k8s") == []  # aged out and forgotten: its place is free again


def test_annotations_row_marks_ack_mute_and_schedule():
    s = mk_store()
    now = s.clock()
    s.annotations.add(now - 10 * H, TL.SCHED)
    s.annotations.add(now - 5.5 * H, TL.ACK, "k8s")
    s.annotations.add(now - 3 * H, TL.ACK, "other")  # not a listed source: left out
    s.annotations.add(now - 8 * H, TL.MUTE)
    s.annotations.add(now - 7 * H, TL.UNMUTE)
    _, lines = draw(s, {"annotations": True, "sources": ["k8s", "net"]}, 60, 6)
    assert lines[1].startswith("notes")
    assert sorted(ch for ch in lines[1][5:] if ch in "AMmS") == ["A", "M", "S", "m"]
    assert lines[2].startswith("K8S")
    _, off = draw(s, {"sources": ["k8s", "net"]}, 60, 6)
    assert off[1].startswith("K8S")
    _, small = draw(s, {"annotations": True}, 40, 3)  # no room for a notes row: it is left out
    assert not small[1].startswith("notes")


def test_store_records_acks_mutes_and_schedule_boundaries(tmp_path):
    clk = FakeClock(T0)
    p = tmp_path / "state.json"
    s = Store(path=p, clock=clk)
    s.register_source("a", 60, widgets={})
    pub(s, "a", Severity.CRIT)
    key = s.problems()[0].key
    s.ack(key)
    s.mute(10)
    clk.advance(120)
    s.unmute()  # lifted early: the recorded end moves to now
    s.annotate(T0 + 60, "sched")
    s.annotate(T0 + 60, "sched")  # the same boundary of another display: one mark
    notes = s.annotations.between(T0 - 1, T0 + 3600)
    assert [(k, src) for _, k, src in notes] == [("ack", "a"), ("mute", ""), ("sched", ""), ("unmute", "")]
    assert notes[-1][0] == T0 + 120
    s.save()
    s2 = Store(path=p, clock=FakeClock(T0 + 200))
    assert s2.annotations.between(T0 - 1, T0 + 3600) == notes
    t = TL.Annotations(limit=5)
    for i in range(20):
        t.add(float(i), TL.SCHED)
    assert len(t.to_doc()) == 5
    t.load("junk")
    t.load([[1, "bogus", ""], "x", [2, "ack", 3]])
    assert len(t.to_doc()) == 5


def test_annotations_fit_minimum_and_large_sizes_and_age_out_on_load():
    s = mk_store()
    now = s.clock()
    s.annotations.add(now - 2 * H, TL.SCHED)
    for w, h in ((40, 8), (160, 45), (240, 67)):
        _, lines = draw(s, {"annotations": True}, w, h)
        assert len(lines) == h and all(len(x) == w for x in lines)
        assert lines[1].startswith("notes") and "S" in lines[1][5:]
    t = TL.Annotations()
    t.load([[now - TL.RETENTION - 10, TL.SCHED, ""], [now - 60, TL.MUTE, ""]], now)
    assert [k for _, k, _ in t.between(0, now + 1)] == [TL.MUTE]


def test_more_uptime_columns_with_names_and_narrow_boxes():
    s = mk_store()
    _, lines = draw(s, {"columns": ["7d", "30d"]}, 70, 5)
    assert lines[0].rstrip().endswith("30d") and "7d" in lines[0] and "24h" in lines[0]
    assert lines[1].count("%") == 3
    _, lines = draw(s, {"columns": ["7d", "30d"], "uptime": False}, 70, 5)
    assert lines[1].count("%") == 2 and "24h" not in lines[0].replace("-24h", "")
    _, lines = draw(s, {"columns": ["7d", "30d"]}, 30, 5)
    assert lines[1].count("%") == 1                       # no room: the extra columns go first
    _, lines = draw(s, {"columns": ["24h", "7d"]}, 70, 5)
    assert lines[1].count("%") == 2                       # the window's own column is not repeated
    for w, h in [(1, 1), (8, 2), (20, 3), (30, 4)]:
        draw(s, {"columns": ["24h", "7d", "30d"]}, w, h)


def _page_marks(store, options, pixels=True, cols=120, rows=36):
    from ttywall.plugins.base import PixelEnv

    store.pages = {"tl": {"title": "Timeline", "grid": {"cols": 12, "rows": 6},
                          "boxes": [{"widget": "timeline", "at": [0, 0, 12, 6], "options": options}]}}
    return render_page(store, "tl", cols, rows, LINUX_BLOCKS, 0, info(page_name="tl", page_count=1, now=store.clock()),
                       pixels=PixelEnv(timezone="UTC") if pixels else None)


def test_pixel_bars_replace_only_the_bar_cells():
    s = mk_store()
    g = _page_marks(s, {})
    assert len(g.pixel_marks) == 1
    m = g.pixel_marks[0]
    text = g.text_lines()
    assert m.h == 3 and all(text[y][m.x:m.x + m.w] == " " * m.w for y in range(m.y, m.y + m.h))
    assert "K8S" in text[m.y] and text[m.y].count("%") == 1
    img = m.widget.render_pixels(None, m.env, m.w * 8, m.h * 16, T0)
    assert img.size == (m.w * 8, m.h * 16)
    colours = {c for _, c in img.crop((0, 0, m.w * 8, 16)).getcolors(10000)}
    assert (255, 85, 85) in colours and (255, 190, 60) in colours       # node1's source: a crit and a warn hour
    assert m.widget.pixel_state(None, m.env, T0) == m.token              # quiet: the same picture
    assert not _page_marks(s, {}, pixels=False).pixel_marks
    assert not _page_marks(s, {"pixels": "off"}).pixel_marks
    assert not _page_marks(s, {"pixels": False}).pixel_marks
