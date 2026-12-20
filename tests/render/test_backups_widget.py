"""The core ``backups`` widget (#49): newest good backup per job across sources."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info
from ttywall.core.pageoptions import check_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import backupswidget as B
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS


def bk(job, age_h, sev=Severity.OK):
    labels = {"backup": job, "backup_last_ok": "" if age_h is None else f"{T0 - age_h * 3600:.0f}"}
    return Item(f"b/{job}", job, sev, "x", labels=labels)


def mk_store() -> Store:
    s = Store(clock=FakeClock(T0))
    for sid in ("k8s", "nas", "pbs"):
        s.register_source(sid, 30, widgets={})
    s.publish("k8s", Snapshot(items=(bk("apps/db-dump", 3), bk("apps/files", 30), bk("apps/old", None),
                                     Item("n1", "node1", Severity.OK, "ready"))))
    s.publish("nas", Snapshot(items=(bk("nightly", 60), bk("apps/db-dump", 1))))
    s.publish("pbs", Snapshot(items=(bk("vm-100", 5),)))
    s.tick()
    return s


def test_merge_newest_and_severity():
    s = mk_store()
    jobs = B.collect(s, {}, T0)
    by = {j.name: j for j in jobs}
    assert by["apps/db-dump"].age == pytest.approx(3600) and by["apps/db-dump"].source == "nas"
    assert by["apps/files"].sev is Severity.WARN and by["nightly"].sev is Severity.CRIT
    assert by["apps/old"].sev is Severity.CRIT and by["apps/old"].age is None
    assert [j.name for j in jobs][:2] == ["apps/old", "nightly"]  # worst first, never before oldest
    assert "n1" not in by


def test_limits_per_job_and_sources():
    s = mk_store()
    o = {"warn_age": "2h", "crit_age": "1d", "jobs": [{"match": "APPS/*", "label": "app", "warn_age": "40h", "crit_age": 100000}]}
    by = {j.name: j for j in B.collect(s, o, T0)}
    assert by["app"].sev is Severity.OK and by["app"].age == pytest.approx(3600)  # label from the job entry
    assert by["vm-100"].sev is Severity.WARN and by["nightly"].sev is Severity.CRIT
    assert {j.source for j in B.collect(s, {"sources": ["pbs"]}, T0)} == {"pbs"}


def test_stale_source_is_dim_and_border():
    s = mk_store()
    s.clock.advance(600)
    s.tick()
    jobs = B.collect(s, {"sources": ["pbs"]}, s.clock())
    assert jobs and not jobs[0].live


def test_options_checked_and_draw_hide_ok():
    page = lambda **o: {"p": {"grid": {"cols": 12, "rows": 4}, "boxes": [{"widget": "backups", "at": [0, 0, 12, 4], "options": o}]}}
    assert check_pages(page(warn_age="26h", crit_age=3600, hide_ok=True, jobs=[{"match": "a*"}]), {}) == []
    assert check_pages(page(warn_age="soon"), {}) and check_pages(page(colour="red"), {})
    s = mk_store()
    g = Grid(38, 6)
    B.draw_backups(Canvas(g, glyphs=LINUX_BLOCKS.glyphs), B.collect(s, {"hide_ok": True}, T0), {"hide_ok": True})
    text = "\n".join(g.text_lines())
    assert "vm-100" not in text and "nightly" in text and "never" in text


def test_hostile_text_is_sanitised():
    s = Store(clock=FakeClock(T0))
    s.register_source("x", 30, widgets={})
    s.publish("x", Snapshot(items=(Item("a", "a", Severity.OK, "", labels={"backup": "a\x1b[2Jb", "backup_last_ok": "nan"}),)))
    s.tick()
    j = B.collect(s, {}, T0)
    assert "\x1b" not in j[0].name and j[0].last_ok is None


@pytest.mark.parametrize("cols,rows", [(40, 8), (80, 24), (160, 45)])
def test_golden(cols, rows):
    s = mk_store()
    s.pages = {"bk": {"title": "Backups", "grid": {"cols": 12, "rows": rows - 2},
                      "boxes": [{"widget": "backups", "at": [0, 0, 12, rows - 2]}]}}
    g = render_page(s, "bk", cols, rows, LINUX_BLOCKS, 0, info(page_name="bk", page_count=1, now=s.clock()))
    check_golden(f"backups_{cols}x{rows}", g)


def test_age_in_hours_below_100h():
    assert [B.fmt_backup_age(x) for x in (30, 600, 30 * 3600, 99 * 3600, 100 * 3600)] == ["30s", "10m", "30h", "99h", "4d"]


def test_keyboard_rows_and_scroll():
    from ttywall.render.cells import BoxMark

    s = mk_store()
    jobs = B.collect(s, {}, T0)
    g = Grid(38, 3)
    c = Canvas(g, glyphs=LINUX_BLOCKS.glyphs)
    c.marker = BoxMark(0, "backups", "BACKUPS", "", 0, 0, 38, 3)
    c.scroll = 2
    B.draw_backups(c, jobs, {})
    assert c.marker.keys == [j.key for j in jobs] and c.marker.first == 2
    assert [r[3] for r in c.marker.rows] == [jobs[2].key, jobs[3].key]
    assert jobs[0].key == "k8s|b/apps/old"
    assert "+1 more  2 above" in g.text_lines()[2]
