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


def rig(cols, rows, prof="linux", goto_key=None, **kw):
    kb = {"mode": "operate", "hints": "always", "keys": {"w": "weather", "c": {"page": "cameras"}}}
    if goto_key:
        kb["goto_key"] = goto_key
    return Rig(FakeClock(1_800_000_000.0), kb, profile=PROFILES[prof], cols=cols, rows=rows, **conf(**kw))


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
    assert "extra7" not in r.screen_text()
    seen = ""
    for _ in range(8):  # page down through the help: the 12th page comes into view on the way
        r.key("pgdn")
        seen += r.screen_text()
    assert "12  " in seen and "extra7" in seen


def test_goto_key_is_written_as_typed():
    """A lowercase go-to key is written lowercase (an uppercase letter would be Shift + the key); F keys as F6."""
    r = rig(160, 45, goto_key="h")
    r.key("?")
    assert "Pages (1-9 jump, h for the list)" in r.screen_text()
    r = rig(160, 45, goto_key="F6")
    r.key("?")
    assert "Pages (1-9 jump, F6 for the list)" in r.screen_text()


def test_help_lines_without_pages_is_unchanged_shape():
    lines = O.help_lines("operate", chooser=False, display="d", dashboard="x", page=1, pages=1, client="c", rows_key=[])
    assert not any("Pages" in (ln if isinstance(ln, str) else ln[0]) for ln in lines)


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden(cols, rows, prof):
    r = rig(cols, rows, prof, n_extra=8, small="cameras")
    r.key("?")
    check(f"help_pages_{cols}x{rows}_{prof}", r.v.last_grid)


def test_help_overlay_shows_the_web_address():
    def text(**kw):
        lines = O.help_lines("operate", chooser=False, display="d", dashboard="x", page=1, pages=1, client="c", rows_key=[], **kw)
        return " ".join(l[0] if isinstance(l, tuple) else l for l in lines)

    lines = O.help_lines("operate", chooser=False, display="d", dashboard="x", page=1, pages=1, client="c", rows_key=[],
                         web="https://ttywall.example.net:8443/")
    assert [l[0].split() for l in lines if isinstance(l, tuple) and l[0].startswith("web interface")] == \
        [["web", "interface", "https://ttywall.example.net:8443/"]]
    assert "web interface" not in text()


def test_web_url_is_the_address_the_display_used():
    """#560: both listeners serve the web interface, so the help overlay names the origin the display connected to
    (the TLS port directly, or the reverse proxy's address with its path prefix); a strange Host header gives nothing."""
    from types import SimpleNamespace

    from aiohttp.test_utils import make_mocked_request

    from ttywall.transport.displayws import web_url

    def ctx(https, prefix=""):
        return SimpleNamespace(auth=SimpleNamespace(is_https=lambda r: https, prefix=lambda r: prefix))

    def req(host):
        return make_mocked_request("GET", "/api/v1/display/ws", headers={"Host": host})

    assert web_url(req("192.0.2.10:8443"), ctx(True)) == "https://192.0.2.10:8443/"
    assert web_url(req("ttywall.example.net"), ctx(True, "/wall")) == "https://ttywall.example.net/wall/"
    assert web_url(req("[2001:db8::1]:8080"), ctx(False)) == "http://[2001:db8::1]:8080/"
    assert web_url(req("evil\x1b[2Jhost"), ctx(True)) == ""
    assert web_url(req("a b"), ctx(True)) == ""
