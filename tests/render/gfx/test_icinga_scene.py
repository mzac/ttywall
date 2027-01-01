"""The Icinga page (#832): the causes model (``render/monitormodel.py``), the page scene and the box picture at several
sizes and in every state. Synthetic data only."""
from __future__ import annotations

import time
from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.icinga_data import NOW, item, view  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import monitormodel as MM  # noqa: E402
from ttywall.render.gfx import icinga as G  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def scene(v, w=1280, h=720, **kw):
    s = make_scene("icinga", w, h, fmt="rgb565", **kw)
    s.set_data(v)
    return s


def causes(*items, **kw):
    return MM.causes(MM.problems(items), NOW, **kw)


def test_a_host_with_its_services_and_the_hosts_behind_it_is_one_cause():
    root = "host/sw1"
    found = causes(item("sw1", None, "DOWN", 40, "PING CRITICAL"), item("a", None, "DOWN", 39, "x", parent=root),
                   item("a", "http", "CRITICAL", 39, "x", parent=root), item("sw1", "snmp", "CRITICAL", 39, "x"),
                   item("b", "http", "CRITICAL", 5, "x"))
    assert [(c.title, c.word, c.n) for c in found] == [("sw1", "DOWN", 4), ("b / http", "CRITICAL", 1)][::-1]
    assert found[1].tag == "host down · 1 host and 2 services behind it" and found[1].detail == "PING CRITICAL"


def test_what_is_behind_a_check_of_a_down_host_belongs_to_the_host():
    found = causes(item("gw", None, "DOWN", 9, "x"), item("gw", "vpn", "CRITICAL", 9, "x"),
                   item("far", "http", "CRITICAL", 8, "x", parent="service/gw!vpn"))
    assert [(c.title, c.n, c.tag) for c in found] == [("gw", 3, "host down · 2 services behind it")]


def test_the_same_check_on_enough_hosts_is_one_cause():
    two = [item(f"node{n}", "ntp", "WARNING", 10 + n, "no answer") for n in (1, 2)]
    assert [c.title for c in causes(*two)] == ["node1 / ntp", "node2 / ntp"]
    three = two + [item("node10", "ntp", "WARNING", 30, "no answer")]
    (c,) = causes(*three)
    assert (c.title, c.n, c.tag) == ("ntp", 3, "same check on 3 hosts") and c.detail.startswith("node1, node2, node10")
    assert c.since == NOW - 11 * 60                                     # its newest member
    assert len(causes(*three, group_checks=4)) == 3


def test_handled_problems_are_apart_from_the_causes():
    m = MM.model(view(), NOW)
    assert (m.total, m.n_causes, m.crit, m.warn, m.unknown, m.n_handled) == (16, 8, 7, 8, 1, 6)
    assert (m.long_open, m.new_hour, m.soft) == (1, 6, 2) and not m.outage
    assert [c.title for c in m.causes[:3]] == ["db-02", "web-01.example.net / http", "nas-01 / disk /srv"]
    assert [c.level for c in m.causes] == ["crit"] * 3 + ["warn"] * 4 + ["unknown"]
    assert m.newest.title == "db-02" and m.newest.new
    assert [(h.title, h.how) for h in m.handled][:2] == [("mail-01 · 3 services", "downtime"),
                                                       ("node5 / raid", "acknowledged")]
    assert m.handled[0].note == "until 18:00 · upgrade" and m.handled[1].note == "6 d ago · disk ordered"
    hidden = MM.model(view(), NOW, comments=False, hour_format="12h")
    assert hidden.handled[0].note == "until 6:00 PM" and hidden.handled[1].note == "6 d ago"
    hash(m)


def test_soft_and_mapped_down_states_are_no_problems():
    soft = item("a", "http", "CRITICAL", 1, "x", soft="1")
    assert MM.problems([soft]) == []
    (p,) = MM.problems([item("a", "x", "UNKNOWN", 1, "y")])
    assert p.level == "unknown"


def test_every_critical_cause_keeps_a_row():
    found = causes(*(item(f"h{n}", f"c{n}", "CRITICAL", n + 1, "x") for n in range(8)),
                   *(item(f"w{n}", f"w{n}", "WARNING", n + 1, "x") for n in range(20)))
    rows = MM.row_plan(found, 546)
    assert len(rows) >= 8 and sum(rows) <= 4
    assert sum(92 if b else 52 for b in rows) <= 546 - 40
    m = MM.Model(causes=tuple(found))
    assert MM.rest_line(m, len(rows)).endswith("none critical")
    assert MM.rest_line(MM.Model(causes=tuple(found[:9])), 8) == "+ 1 more cause  ·  1 problem  ·  none critical"


def test_one_problem_is_singular_and_none_is_all_clear():
    m = MM.model(replace(view(), items=(item("a", "http", "CRITICAL", 3, "x"),)), NOW)
    assert (m.total, m.n_causes) == (1, 1) and MM.plural(m.total, "problem") == "1 problem"
    assert m.newest == m.causes[0]
    m = MM.model(view("clear"), NOW)
    assert (m.total, m.n_handled, m.level) == (0, 3, "ok") and not G._alarms(m)
    assert m.last_recovered == ("web-01.example.net / http", "CRITICAL", "3 h 12", "9 min")


def test_outage():
    m = MM.model(view("outage"), NOW)
    assert m.outage and (m.total, m.n_causes) == (473, 9)
    first = m.causes[0]
    assert (first.title, first.n) == ("core-sw-01", 451) and "38 hosts and 412 services" in first.tag
    assert m.newest is first
    assert G._alarms(m) == [("crit", "outage · 39 hosts down"), ("crit", "465 critical")]
    assert [r.level for r in m.health if r.label in ("Check latency", "Late checks", "Cluster")] == ["warn"] * 3


def test_an_outage_of_thousands_of_items_is_quick():
    items = [item("sw", None, "DOWN", 5, "x")] + [item(f"h{n % 300}", f"port {n}", "CRITICAL", 5, "x",
                                                       parent="host/sw") for n in range(5000)]
    v = replace(view(), items=tuple(items))
    start = time.perf_counter()
    m = MM.model(v, NOW)
    assert time.perf_counter() - start < 1.0 and m.n_causes == 1 and len(m.causes) <= MM.MAX_CAUSES


def test_history_gaps_stay_gaps():
    rows = [(int(NOW // 300) * 300 - 300 * k, 1, 0, 0, 0, 0) for k in (0, 1, 5)]
    h = MM.history(rows, NOW, 6)
    assert len(h) == 72 and [i for i, b in enumerate(h) if b] == [66, 70, 71]
    m = MM.model(view(history=rows), NOW)
    assert m.since == "14:00" and "since 14:00" in G.footer_text(m)


@pytest.mark.parametrize("state,word", [(SourceState.STALE, "data is stale"), (SourceState.FAILED, "Icinga cannot be read"),
                                        (SourceState.AUTH_FAILED, "Icinga refused the login")])
def test_no_values_from_a_source_that_is_not_fresh(state, word, caplog):
    m = MM.model(view(state=state), NOW)
    assert m.reason == word and not m.causes and G._alarms(m) == [("unknown", word)]
    scene(view(state=state)).render(NOW)
    G.box_picture(m, 640, 360)
    assert "failed:" not in caplog.text and "part failed" not in caplog.text
    assert MM.model(None, NOW).reason == "source not found"


def test_labels_from_the_source_are_cleaned():
    bad = item("a\x1b[2J", "x\ny", "CRITICAL", 1, "o\x07" + "z" * 400, handled="bogus", comment="c\r\n" * 90,
               handled_since="nan", until="x")
    (p,) = MM.problems([bad])
    assert all(s.isprintable() and len(s) <= 100 for s in (p.host, p.service, p.title, p.detail, p.comment))
    assert (p.handled, p.handled_since, p.until) == ("ack", 0.0, 0.0)


@pytest.mark.parametrize("kind", ["normal", "outage", "clear"])
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (480, 270), (320, 200)])
def test_page_renders_at_every_size(kind, size, caplog):
    assert scene(view(kind), *size).render(NOW).size == size
    assert "part failed" not in caplog.text and "picture failed" not in caplog.text


@pytest.mark.parametrize("size", [(960, 540), (640, 640), (480, 270), (400, 200), (1400, 360), (256, 96), (80, 48)])
def test_box_renders_at_every_size(size):
    for m in (MM.model(view(), NOW), MM.model(view("outage"), NOW), MM.model(view("clear"), NOW), MM.model(None, NOW)):
        assert G.box_picture(m, *size).size == size


def test_long_names_do_not_overlap(monkeypatch):
    """Every text of a cause row ends before the next one begins."""
    drawn: list[tuple[float, float, float]] = []
    real = wx.C.text

    def record(c, x, y, s, size, *a, **k):
        w = c.tw(s, size, k.get("bold", False))
        anchor = k.get("anchor", "ls")
        x0 = x - w if anchor[0] == "r" else x - w / 2 if anchor[0] == "m" else x
        if s:
            drawn.append((y, x0, x0 + w))
        return real(c, x, y, s, size, *a, **k)

    monkeypatch.setattr(wx.C, "text", record)
    long = "w" * 60
    for big in (True, False):
        drawn.clear()
        k = MM.Cause("crit", "CRITICAL", long, long, long, NOW, 99999, True, "59 min", 1)
        G.cause_row(P_canvas(), 0, 0, 834, k, big)
        for y, x0, x1 in drawn:
            assert x0 >= -1 and x1 <= 835
        for y in {d[0] for d in drawn}:
            spans = sorted((a, b) for yy, a, b in drawn if yy == y)
            assert all(b <= c + 1 for (_, b), (c, _) in zip(spans, spans[1:])), (big, spans)


def P_canvas():
    from ttywall.render.gfx import pagekit as P

    return P.canvas(960, 540, 1.0)


def test_only_what_changed_is_drawn_again():
    s = scene(view())
    a = s.render(NOW)
    assert s.render(NOW + 0.5) is a
    s.render(NOW + 60)                                  # the next minute: the ages
    assert s.drawn["attention"] == 1 and s.drawn["handled"] == 1 and s.drawn["causes"] == 2


NRPE = "CHECK_NRPE STATE CRITICAL: Socket timeout after 10 seconds."


def silent(host, n, word="CRITICAL", kind="nrpe timeout", first=10, **labels):
    return [item(host, f"check{i}", word, first + i, NRPE, agent=kind, **labels) for i in range(n)]


def test_a_host_whose_agent_does_not_answer_is_one_cause():
    (c,) = causes(*silent("node1", 10), item("node1", "late", "UNKNOWN", 90, NRPE, agent="nrpe timeout"))
    assert (c.title, c.tag, c.n, c.crit) == ("node1", "agent not answering, 11 services", 11, 10)
    assert (c.level, c.word, c.since, c.age) == ("crit", "CRITICAL", NOW - 90 * 60, "1 h 30")
    assert c.detail == NRPE and not c.new


def test_other_outputs_kinds_hosts_and_the_minimum_stay_apart():
    found = causes(*silent("node1", 3), item("node1", "disk", "CRITICAL", 1, "DISK CRITICAL"),
                   item("node1", "ssh", "CRITICAL", 2, "x", agent="ssh login"), *silent("node2", 2))
    assert sorted((c.title, c.n) for c in found) == [("node1", 3), ("node1 / disk", 1), ("node1 / ssh", 1),
                                                     ("node2 / check0", 1), ("node2 / check1", 1)]
    assert len(causes(*silent("node1", 3), agent_checks=4)) == 3
    # the folded ones no longer count for "same check on several hosts"
    found = causes(*silent("node1", 3), *silent("node2", 1), *silent("node3", 1))
    assert sorted((c.title, c.n) for c in found) == [("node1", 3), ("node2 / check0", 1), ("node3 / check0", 1)]


def test_acknowledged_ones_stay_under_handled_and_a_down_host_wins():
    v = view()
    items = [*silent("node1", 3), item("node1", "raid", "CRITICAL", 5, NRPE, agent="nrpe timeout", handled="ack")]
    m = MM.model(replace(v, items=tuple(items)), NOW)
    assert [(c.title, c.n) for c in m.causes] == [("node1", 3)] and m.n_handled == 1
    down = causes(item("node1", None, "DOWN", 12, "PING CRITICAL"), *silent("node1", 3))
    assert [(c.word, c.n) for c in down] == [("DOWN", 4)]


def test_a_check_that_others_depend_on_is_listed_once():
    root = item("node1", "agent", "CRITICAL", 10, NRPE, agent="nrpe timeout")
    (c,) = causes(root, *silent("node1", 3, parent=root.key))
    assert (c.title, c.tag, c.n) == ("node1 / agent", "3 services behind it", 4)


def test_the_text_box_shows_the_silent_host():
    from tests.plugins import harness
    from ttywall.plugins._icinga_box import StatusWidget

    v = replace(view(), items=tuple(silent("node1", 11)))
    for w, h in ((40, 8), (160, 45), (240, 67)):
        rows = harness.render(StatusWidget({}), v, w, h, harness.LINUX).splitlines()
        assert "11 problems in 1 cause" in rows[0] and "node1 (11)" in rows[1] and "agent not ans" in rows[1]
