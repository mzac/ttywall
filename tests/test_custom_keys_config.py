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
    c = build_config(data({"k": "p2", "o": {"page": "p1"}, "w": {"dashboard": "alt"}, "j": {"screen": "toggle"},
                           "z": {"rotate": "toggle"}, "i": {"identify": True}, "f6": "p1"}))
    keys = c.dashboards["main"].keys
    assert keys["k"] == K.KeyBinding("page", "p2") and keys["o"] == K.KeyBinding("page", "p1")
    assert keys["w"] == K.KeyBinding("dashboard", "alt") and keys["j"] == K.KeyBinding("screen", "toggle")
    assert keys["z"] == K.KeyBinding("rotate", "toggle") and keys["i"] == K.KeyBinding("identify")
    assert "f6" in keys


@pytest.mark.parametrize("key,why", [("n", "n is built in (next page)"), ("p", "p is built in (previous page)"),
                                     ("a", "a is built in"), ("q", "q is built in"), ("d", "d is built in"),
                                     ("m", "m is built in"), ("s", "s is built in (radar sweep)"),
                                     ("+", "built in"), ("1", "1 is built in (page 1)"), ("0", "0 is built in"),
                                     ("x", "x is built in (dismiss message)"),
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


def test_every_builtin_key_where_custom_keys_act_is_reserved():
    from ttywall.core.keyboard import _ALWAYS, _CUSTOM_CONTEXTS, _TABLE

    for ctx, table in _TABLE.items():
        for key in table:
            if ctx in _CUSTOM_CONTEXTS or key in _ALWAYS:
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


def test_function_keys_in_either_case_and_a_letter_keeps_its_case():
    keys = build_config(data({"F6": "p1", "f": "p2", "F": "p1"})).dashboards["main"].keys
    assert set(keys) == {"f6", "f", "F"}
    with pytest.raises(ConfigError, match="bound twice"):
        build_config(data({"F6": "p1", "f6": "p2"}))
    with pytest.raises(ConfigError, match=re.escape("f1 is built in (help)")):
        build_config(data({"F1": "p1"}))


def test_shown_text_of_keys():
    b = {"f": K.KeyBinding("page", "p1"), "F": K.KeyBinding("page", "p2"), "f10": K.KeyBinding("identify"),
         "f2": K.KeyBinding("screen", "toggle")}
    assert [h[0] for h in K.custom_hints(b)] == ["F", "f", "F2", "F10"]  # f stays f; F10 after F2
    assert [r[0] for r in K.custom_help(b)] == ["F", "f", "F2", "F10"]


def test_a_display_with_a_dashboard_checks_the_dashboards_pages_not_its_own_list():
    # Config.page_names_for: the dashboard wins over the display's own pages list
    d = data(disp_keys={"k": "radar"})
    d["displays"]["d1"]["pages"] = ["radar"]
    with pytest.raises(ConfigError, match="not one of the pages shown here"):
        build_config(d)
    d["displays"]["d1"]["keyboard"]["keys"] = {"k": "p2"}
    assert build_config(d).displays["d1"].keyboard.keys["k"].arg == "p2"


def test_a_key_that_only_acts_in_an_open_box_can_be_bound():
    """``c`` cancels a timer only inside an opened timer box, where custom keys never act: it stays free (#155, #105)."""
    from ttywall.core.keyboard import key_error

    assert key_error("c") is None
