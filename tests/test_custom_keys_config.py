"""Custom display keys (#155): validation of ``keys:`` on dashboards and displays, on every write path."""

from __future__ import annotations

import re

import pytest

from ttywall.config import ConfigError, build_config
from ttywall.core import keyboard as K


def data(dash_keys=None, disp_keys=None, **over):
    d = {
        "plugins": [{"id": "nas", "type": "clock"}],
        "pages": {n: {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]} for n in ("p1", "p2", "radar")},
        "dashboards": {"main": {"pages": ["p1", "p2"], **({"keys": dash_keys} if dash_keys is not None else {})},
                       "alt": {"pages": ["p1", "radar"]}},
        "displays": {"d1": {"dashboard": "main", **({"keyboard": {"keys": disp_keys}} if disp_keys is not None else {})}},
    }
    d.update(over)
    return d


def test_valid_bindings_in_every_shape():
    c = build_config(data({"k": "p2", "o": {"page": "p1"}, "w": {"dashboard": "alt"}, "x": {"screen": "toggle"},
                           "z": {"rotate": "toggle"}, "i": {"identify": True}, "f6": "p1"}))
    keys = c.dashboards["main"].keys
    assert keys["k"] == K.KeyBinding("page", "p2") and keys["o"] == K.KeyBinding("page", "p1")
    assert keys["w"] == K.KeyBinding("dashboard", "alt") and keys["x"] == K.KeyBinding("screen", "toggle")
    assert keys["z"] == K.KeyBinding("rotate", "toggle") and keys["i"] == K.KeyBinding("identify")
    assert "f6" in keys


@pytest.mark.parametrize("key,why", [("n", "n is built in (next page)"), ("p", "p is built in (previous page)"),
                                     ("a", "a is built in"), ("q", "q is built in"), ("d", "d is built in"),
                                     ("m", "m is built in"), ("s", "s is built in (radar sweep)"),
                                     ("+", "built in"), ("1", "1 is built in (page 1)"), ("0", "0 is built in"),
                                     ("f1", "f1 is built in (help)"), ("f5", "f5 is built in (repaint)"),
                                     ("space", "space is built in"), ("enter", "enter is built in"),
                                     ("up", "up is built in")])
def test_builtin_keys_are_refused_with_the_reason(key, why):
    with pytest.raises(ConfigError, match=re.escape(why)):
        build_config(data({key: "p1"}))
    with pytest.raises(ConfigError, match=re.escape(why)):
        build_config(data(disp_keys={key: "p1"}))


def test_unbindable_names():
    for key in ("Ä", "ab", "f13", "%", "tab"):
        with pytest.raises(ConfigError):
            build_config(data({key: "p1"}))


def test_every_builtin_key_is_reserved():
    from ttywall.core.keyboard import _TABLE

    for table in _TABLE.values():
        for key in table:
            assert K.key_error(key), key
    assert K.key_error("k") is None and K.key_error("f2") is None and K.key_error("f12") is None


def test_unknown_or_foreign_page_is_refused():
    with pytest.raises(ConfigError, match="unknown page 'nope'"):
        build_config(data({"k": "nope"}))
    with pytest.raises(ConfigError, match="not one of the pages shown here"):
        build_config(data({"k": "radar"}))  # a page, but not on this dashboard
    with pytest.raises(ConfigError, match="not one of the pages shown here"):
        build_config(data(disp_keys={"k": "radar"}))  # the display shows dashboard main
    c = build_config(data(disp_keys={"k": "p2"}))
    assert c.displays["d1"].keyboard.keys["k"].arg == "p2"


def test_display_with_no_dashboard_may_name_any_page():
    d = data()
    d["displays"] = {"d1": {"keyboard": {"keys": {"k": "radar"}}}}
    assert build_config(d).displays["d1"].keyboard.keys["k"].arg == "radar"
    d["displays"] = {"d1": {"pages": ["p1"], "keyboard": {"keys": {"k": "radar"}}}}
    with pytest.raises(ConfigError):
        build_config(d)


def test_bad_shapes_and_unknown_dashboard():
    for bad in ({"k": {"page": "p1", "screen": "on"}}, {"k": {"screen": "maybe"}}, {"k": {"launch": "x"}},
                {"k": {"identify": "yes"}}, {"k": {"page": ""}}, {"k": {}}):
        with pytest.raises(ConfigError):
            build_config(data(bad))
    with pytest.raises(ConfigError, match="unknown dashboard 'zz'"):
        build_config(data({"k": {"dashboard": "zz"}}))
    with pytest.raises(ConfigError, match="at most"):
        build_config(data({c: "p1" for c in "cefghijklotuvwxyzBCDEFGHIJKLMNOPQRSTUVWXYZ"}))
