"""The Pages section of the help overlay (#575): numbers, custom keys, the shown page, too small pages, goldens at
40x8 and 160x45. Synthetic data only."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.transport.test_keys import Rig
from tests.transport.test_keys_golden import PROFILES, check
from ttywall.render import overlays as O

NAMES = ["overview", "network", "weather", "cameras"]


def conf(n_extra=0, small=None):
    names = NAMES + [f"extra{i}" for i in range(n_extra)]
    pages = {n: {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]} for n in names}
    pages["network"]["title"] = "Network health"
    if small:
        pages[small]["min_size"] = {"cols": 200, "rows": 60}
    return {"pages": pages, "dashboards": {"main": {"pages": names, "every": 10}}}


def rig(cols, rows, prof="linux", **kw):
    return Rig(FakeClock(1_800_000_000.0), {"mode": "operate", "hints": "always", "keys": {"w": "weather", "c": {"page": "cameras"}}},
               profile=PROFILES[prof], cols=cols, rows=rows, **conf(**kw))


def test_pages_section_lists_every_page_with_keys_and_marker():
    r = rig(160, 45)
    r.key("?")
    t = r.screen_text()
    assert "Pages (1-9 jump, G for the list)" in t
    for needle in ("1  ", "overview", "Network health", "w   weather", "c   cameras"):
        assert needle in t
    cur = [ln for ln in t.splitlines() if "(shown)" in ln]
    assert len(cur) == 1 and cur[0].split("|")[0].count("overview") == 1


def test_too_small_pages_are_marked():
    r = rig(160, 45, small="cameras")
    r.key("?")
    row = next(ln for ln in r.screen_text().splitlines() if "cameras" in ln and "(too small)" in ln)
    assert "(too small)" in row


def test_pages_past_nine_are_numbered_and_scroll_at_40x8():
    r = rig(40, 8, n_extra=8)
    r.key("?")
    ov = r.v.keys.overlay
    r.key(*["pgdn"] * 6)
    assert "extra7" in r.screen_text() or ov.scroll > 0


def test_help_lines_without_pages_is_unchanged_shape():
    lines = O.help_lines("operate", chooser=False, display="d", dashboard="x", page=1, pages=1, client="c", rows_key=[])
    assert not any("Pages" in (ln if isinstance(ln, str) else ln[0]) for ln in lines)


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden(cols, rows, prof):
    r = rig(cols, rows, prof, n_extra=8, small="cameras")
    r.key("?")
    check(f"help_pages_{cols}x{rows}_{prof}", r.v.last_grid)
