"""Custom keys (#155) on the display: dispatch per mode, display override, what the client is asked for, hints, help."""

from __future__ import annotations

import pytest

from tests.transport.test_keys import Rig
from ttywall.core import keyboard as K

DASH = {"main": {"pages": ["p1", "p2", "p3"], "every": 10, "keys": {"k": "p3", "w": {"dashboard": "alt"}}},
        "alt": {"pages": ["p2"]}}


def rig(clock, kb=None, **kw):
    return Rig(clock, kb, dashboards=DASH, **kw)


def test_client_is_asked_for_builtin_plus_bound_keys_only(clock):
    r = rig(clock, {"keys": {"h": "p2", "F6": "p1"}} if False else {"keys": {"h": "p2", "f6": "p1"}})
    assert set(r.sent_keys) == set(K.keys_for("navigate")) | {"k", "w", "h", "f6"}
    assert "z" not in r.sent_keys and "a" not in r.sent_keys


def test_off_mode_asks_for_nothing(clock):
    r = rig(clock, {"mode": "off", "keys": {"h": "p2"}})
    assert r.sent_keys is None and r.v.keys is None


@pytest.mark.parametrize("mode", ["navigate", "operate"])
def test_page_key_goes_through_the_controller(clock, mode):
    r = rig(clock, {"mode": mode})
    r.key("k")
    assert r.v.page == "p3"
    assert ("display desk-1 keyboard", "key k", "page p3") in r.audit
    prov = r.store.display_prov("d1")["page"]
    assert prov["by"] == "keyboard at desk-1"
    r.key("1")
    assert r.v.page == "p1"


def test_display_binding_overrides_the_dashboards_per_key(clock):
    r = rig(clock, {"keys": {"k": "p2"}})
    r.key("k")
    assert r.v.page == "p2"
    r.key("w")  # the dashboard's other key still works
    assert r.store.display_state("d1")["dashboard"] == "alt"


def test_keys_change_with_the_dashboard(clock):
    r = rig(clock, {"keys": {"h": "p2"}})
    assert "k" in r.sent_keys
    r.key("w")  # dashboard alt: no custom keys of main, the display's own stay
    r.pass_(0.5)
    assert "k" not in r.sent_keys and "h" in r.sent_keys


def test_unbound_names_and_stale_pages_do_nothing(clock):
    r = rig(clock)
    r.reg.keyboard.on_key(r.v, "z")
    assert r.v.page == "p1"
    r.key("w")  # alt shows p2 only; main's key k (p3) is gone
    r.v.keys.sent = r.v.keys.sent | {"k"}
    r.key("k")
    assert r.v.page != "p3"


def test_screen_rotate_identify_actions(clock):
    r = rig(clock, {"keys": {"j": {"screen": "toggle"}, "z": {"rotate": "toggle"}, "i": {"identify": True}}})
    assert r.v.screen_on and r.v.rotating
    r.key("z")
    assert not r.v.rotating
    r.key("z")
    assert r.v.rotating
    r.key("i")
    assert any("identify" in c for c in r.control)
    r.key("j")
    assert not r.v.screen_on
    r.key("j")  # a key on a dark screen wakes it
    assert r.v.screen_on


def test_hint_bar_lists_custom_keys_after_builtins_and_help_last(clock):
    r = rig(clock, {"mode": "operate", "hints": "always", "keys": {"h": "p2"}})
    hints = r.reg.keyboard.footer(r.v, clock())[0]
    names = [h[0] for h in hints]
    assert names[-1] == "?" and names[-4:-1] == ["h", "k", "w"]
    assert names.index("m") < names.index("h")
    assert ("h", "p2", 20) in hints
    # lowest priority: dropped before any built-in
    assert min(h[2] for h in hints if h[0] in "hkw") > max(h[2] for h in hints if h[0] not in "hkw?")
    wide = rig(clock, {"mode": "operate", "hints": "always", "keys": {"h": "p2"}}, cols=200)
    foot = wide.screen_text().splitlines()[-1]
    assert "m mute" in foot and foot.index("m mute") < foot.index("h p2") < foot.index("k p3") < foot.index("? help")
    assert "h p2" not in r.screen_text().splitlines()[-1]  # narrow: the custom keys go first


def test_no_custom_hints_inside_an_overlay(clock):
    r = rig(clock, {"hints": "always"})
    r.key("?")
    hints = r.reg.keyboard.footer(r.v, clock())[0]
    assert all(h[0] not in ("k", "w") for h in hints)
    r.key("k")  # in the help overlay a custom key does nothing
    assert r.v.page == "p1"


def test_help_overlay_has_a_custom_keys_section(clock):
    r = rig(clock, {"keys": {"h": "p2"}})
    r.key("?")
    text = r.screen_text()
    assert "Custom keys" in text and "go to p3" in text and "switch to dashboard alt" in text and "go to p2" in text


def test_no_section_without_bindings(clock):
    r = Rig(clock)
    r.key("?")
    assert "Custom keys" not in r.screen_text()


def test_picture_help_rows():
    rows = K.gfx_key_help("navigate", K.custom_help({"k": K.KeyBinding("page", "kube")}))
    assert rows[-2:] == [("Custom keys", ""), ("k", "go to kube")]
    assert K.gfx_key_help("navigate")[-1][0] != "k"
    assert K.with_custom([("a", "x", 1), ("?", "help", 0)], [("k", "kube", 20)]) == [
        ("a", "x", 1), ("k", "kube", 20), ("?", "help", 0)]


def test_off_mode_ignores_a_bound_key(clock):
    r = rig(clock, {"mode": "off"})
    assert r.reg.keyboard.on_key(r.v, "k") == "ignored"
    r.pass_()
    assert r.v.page == "p1" and not r.audit


def test_a_custom_key_on_a_radar_picture_in_and_out_of_radar_control(clock):
    pytest.importorskip("PIL")
    from tests.transport.test_gfx_pages import _kb_rig, _press

    r = _kb_rig(clock, keys={"t": "text"})
    assert "t" in r.reg.keyboard.bindings(r.v) and r.v.page == "radar"
    assert ("t", "text", 20) in r.pumps[0].scene._hints[0]
    _press(r, clock, "t")  # outside radar control
    assert r.v.page == "text"
    r.go("radar")
    _press(r, clock, "enter", "t")  # in radar control: the letter is still the custom key
    assert r.v.page == "text"


def test_f12_identifies_by_default_and_a_custom_f12_wins(clock):
    r = rig(clock)
    assert "f12" in r.sent_keys
    r.key("f12")
    assert any("identify" in c for c in r.control)
    r2 = rig(clock, {"keys": {"f12": "p3"}})
    r2.key("f12")
    assert r2.v.page == "p3" and not any("identify" in c for c in r2.control)
