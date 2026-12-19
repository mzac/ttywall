"""Code scanning findings: linear-time parsing of user input and a font name that cannot leave the font directory."""

from __future__ import annotations

import time

import pytest

from ttywall.core.dashboards import font_cell
from ttywall.plugins.kubernetes import slim
from ttywall.web.api_write import ApiError, _no_url_creds
from ttywall.web.context import redact, redact_urls


def _fast(fn, *args) -> None:
    t = time.monotonic()
    fn(*args)
    assert time.monotonic() - t < 0.5


def test_font_cell_same_answers_and_linear():
    assert font_cell("Uni2-Terminus16") == (8, 16)
    assert font_cell("Uni2-Terminus24x12") == (12, 24)
    assert font_cell("a1x2x10") is None and font_cell("a1x8x10") == (10, 8)
    assert font_cell("Lat15-Fixed18") == (10, 18)
    assert font_cell("x12") == (6, 12)
    assert font_cell("12x") is None and font_cell("") is None and font_cell("Font") is None
    assert font_cell("Font100") is None
    _fast(font_cell, "0" * 200_000 + "a")
    _fast(font_cell, "0x" * 100_000 + "a")


def test_font_cell_matches_the_old_regex():
    import random
    import re
    old = re.compile(r"(\d+)(?:x(\d+))?$")
    rnd = random.Random(7)
    for _ in range(5000):
        name = "".join(rnd.choice("01289xX-a") for _ in range(rnd.randint(0, 9)))
        m = old.search(name)
        want = None
        if m and 6 <= int(m.group(1)) <= 64:
            h = int(m.group(1))
            w = int(m.group(2)) if m.group(2) else {12: 6, 14: 8, 16: 8, 18: 10, 20: 10, 22: 11, 24: 12, 28: 14,
                                                     32: 16}.get(h, (h + 1) // 2)
            want = (w, h) if w >= 4 else None
        assert font_cell(name) == want, name


def test_url_credentials_check_same_answers_and_linear():
    for bad in ("http://u:p@host/x", "rtsp://admin:@cam.example.net/s", "a b://:x@h"):
        with pytest.raises(ApiError):
            _no_url_creds("url", bad)
    for good in ("http://user@host/x", "http://host/a:b@c", "https://example.com:8443/", "user:pw@host"):
        _no_url_creds("url", good)
    _fast(_no_url_creds, "url", "://:" + ":" * 200_000)
    _fast(_no_url_creds, "url", "://" * 100_000)


def test_url_credentials_masked_same_as_before():
    assert redact_urls("rtsp://admin:pw@cam.example.net/s and http://u@h/") == \
        "rtsp://(hidden)@cam.example.net/s and http://u@h/"
    assert redact({"url": "http://a:b@h:80/x"}) == {"url": "http://(hidden)@h:80/x"}
    _fast(redact_urls, "://:" + ":" * 200_000)


def test_node_roles_from_labels():
    node = {"metadata": {"name": "node1", "labels": {"node-role.kubernetes.io/control-plane": "",
                                                     "node-role.kubernetes.io/": "", "x.node-role.kubernetes.io/a": "",
                                                     "node-role.kubernetes.io/b/c": "", "kubernetes.io/os": "linux"}}}
    assert slim("nodes", node, "a")["metadata"]["roles"] == ["b/c", "control-plane"]


@pytest.mark.parametrize("name", ["../../../etc/passwd", "../console/Uni2-Terminus16", "/etc/passwd", "..",
                                  "a/b", "a\\b", "", "x" * 65, None])
def test_bundled_font_never_leaves_its_directory(name):
    pytest.importorskip("PIL")
    from ttywall.render import fontpreview as FP
    assert FP.bundled(name) is None


def test_bundled_font_found():
    pytest.importorskip("PIL")
    from ttywall.render import fontpreview as FP
    p = FP.bundled("Uni2-Terminus16")
    assert p is not None and p.parent.resolve() == FP.CONSOLE_DIR.resolve()
