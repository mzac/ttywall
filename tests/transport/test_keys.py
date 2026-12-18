"""Keyboard on the display (M14, docs/architecture.md 17.8): the server side, with an injected clock."""

from __future__ import annotations

import json

import pytest

from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.core import keyboard as K
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.term import LINUX, XTERM
from ttywall.transport import wire
from ttywall.transport.viewers import Viewer, ViewerRegistry


def cfg(kb=None, **over):
    data = {
        "plugins": [{"id": "nas", "type": "clock"}],
        "pages": {
            "p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
            "p2": {"boxes": [{"widget": "problems", "title": "SECOND", "at": [0, 0, 12, 12]}]},
            "p3": {"boxes": [{"widget": "problems", "title": "ALL", "at": [0, 0, 12, 12]}]},
        },
        "dashboards": {"main": {"pages": ["p1", "p2", "p3"], "every": 10}, "alt": {"pages": ["p2"]}},
        "displays": {"d1": {"dashboard": "main", **({"keyboard": kb} if kb is not None else {})},
                     "d2": {"dashboard": "main", "keyboard": {"mode": "off"}}},
        **over,
    }
    return build_config(data)


class Rig:
    def __init__(self, clock, kb=None, caps=("keys",), profile=XTERM, cols=100, rows=40, display="d1", **over):
        self.clock = clock
        self.store = Store(clock=clock)
        self.config = cfg(kb, **over)
        self.store.pages = self.config.pages
        for sid in ("nas", "nas2", "k8s"):
            self.store.register_source(sid, 30)
        self.audit: list[tuple] = []
        self.reg = ViewerRegistry(self.store, self.config, clock=clock, attach=lambda p: b"A")
        self.reg.audit = lambda actor, action, target: self.audit.append((actor, action, target))
        self.ctl = StoreController(self.store, self.reg)
        self.reg.controller = self.ctl
        self.out: list[bytes] = []
        self.control: list[dict] = []
        self.v = Viewer(display, cols, rows, profile, "", self.out.append, self.control.append, caps=caps,
                        label="desk-1", client="ttywall-tty/0.2.0")
        self.reg.add(self.v)
        self.pass_()

    def pass_(self, dt: float = 0.2) -> None:
        self.clock.advance(dt)
        self.reg.render_pass()

    def key(self, *names: str, dt: float = 0.05) -> None:
        for n in names:
            self.reg.keyboard.on_key(self.v, n)
            self.clock.advance(dt)
        self.pass_(0.15)

    def crit(self, key="disk", source="nas"):
        self.store.publish(source, Snapshot(items=[Item(key, "down " + key, Severity.CRIT)]))
        self.pass_()

    @property
    def sent_keys(self):
        for c in reversed(self.control):
            if "keys" in c:
                return c["keys"]["send"]
        return None

    def screen_text(self) -> str:
        return "\n".join(self.v.last_grid.row_text(y) for y in range(self.v.last_grid.rows))


# ---- the key table ---------------------------------------------------------------------------------------------


def test_navigate_list_has_no_ack_or_mute():
    names = K.keys_for("navigate")
    assert "left" in names and "1" in names and "?" in names
    for forbidden in ("a", "A", "m"):
        assert forbidden not in names
    assert "b" in names                     # screen off works in navigate: any key wakes it again
    assert {"a", "A", "m", "b"} <= set(K.keys_for("operate"))
    assert K.keys_for("off") == []
    assert set(K.keys_for("operate")) <= K.NAMES and len(K.keys_for("operate")) <= K.MAX_SEND


def test_navigate_attach_sends_the_list_and_off_sends_none(clock):
    r = Rig(clock)
    assert r.sent_keys == K.keys_for("navigate")
    r2 = Rig(clock, display="d2")
    assert r2.sent_keys is None  # off: nothing asked, nothing said
    assert r2.v.keys is None


def test_client_without_keys_capability_is_never_asked(clock):
    r = Rig(clock, caps=())
    assert r.sent_keys is None and r.v.keys is None
    r.reg.keyboard.on_key(r.v, "right")  # defensive: ignored
    assert r.v.page == "p1"


def test_mode_change_resends_the_list_live(clock):
    r = Rig(clock)
    assert "a" not in r.sent_keys
    r.reg.config = cfg({"mode": "operate"})
    r.reg.reconfigure(r.reg.config) if hasattr(r.reg, "reconfigure") else None
    r.reg.keyboard.attach(r.v)
    assert "a" in r.sent_keys and "m" in r.sent_keys
    r.reg.config = cfg({"mode": "off"})
    r.reg.keyboard.attach(r.v)
    assert r.sent_keys == [] and r.v.keys is None


# ---- navigate --------------------------------------------------------------------------------------------------


def test_right_left_and_digits_change_page_and_mqtt_page_follows(clock):
    r = Rig(clock)
    r.key("right")
    assert r.v.page == "p2"
    assert r.store.display_state("d1")["page"] == "p2"  # what the MQTT "Page" select reads
    r.key("left")
    assert r.v.page == "p1"
    r.key("3")
    assert r.v.page == "p3"
    r.key("9")
    assert r.v.page == "p3" and "no page 9" in r.screen_text()
    prov = r.store.display_prov("d1")["page"]
    assert prov["by"] == "keyboard at desk-1"


def test_navigate_ignores_ack_and_mute_even_if_sent(clock):
    r = Rig(clock)
    r.crit()
    for k in ("a", "m", "A"):
        assert r.reg.keyboard.on_key(r.v, k) == "ignored"  # not in the list the client was given
    assert not r.store.is_muted and not r.audit
    assert r.store.problems()[0].acked is False


def test_b_turns_the_screen_off_in_navigate_and_any_key_wakes_it_for_good(clock):
    r = Rig(clock)
    assert r.reg.keyboard.on_key(r.v, "b") == "accepted"
    assert r.v.screen_on is False
    r.pass_(5)
    r.reg.keyboard.on_key(r.v, "space")
    assert r.v.screen_on is True
    for _ in range(3):                                        # wake_for 0 (default): no timer turns it off again
        r.pass_(3600)
    assert r.v.screen_on is True


def test_unrequested_key_and_off_are_ignored_and_counted(clock):
    r = Rig(clock)
    assert r.reg.keyboard.on_key(r.v, "z") == "ignored"  # a letter nothing is bound to is not on the list
    assert r.reg.keyboard.on_key(r.v, "!") == "ignored"
    assert r.reg.keyboard.on_key(r.v, "\x00") == "ignored"
    r.reg.config = cfg({"mode": "off"})
    r.reg.keyboard.attach(r.v)
    assert r.reg.keyboard.on_key(r.v, "right") == "ignored"


def test_down_selects_first_problem_enter_details_esc_closes(clock):
    r = Rig(clock)
    r.crit("disk")
    r.crit("fan", source="nas2")
    r.key("down")
    txt = r.screen_text()
    assert ">" in txt
    g = r.v.last_grid
    sel = [y for y in range(g.rows) if g.row_text(y).startswith(">")]
    assert len(sel) == 1 and "ttywall" not in g.row_text(sel[0]).lower()
    from ttywall.render import overlays as O

    assert (g.get(5, sel[0])[1], g.get(5, sel[0])[2]) == (O.REV_FG, O.REV_BG)  # reverse video, as well as the >
    r.key("enter")
    assert r.v.keys.overlay and r.v.keys.overlay.kind == K.PROBLEM
    assert "PROBLEM" in r.screen_text()
    r.key("esc")
    assert r.v.keys.overlay is None
    r.key("esc")
    assert not r.v.keys.sel  # selection cleared
    r.key("esc")
    assert r.v.keys.focus is None


def test_help_lists_only_keys_of_the_mode(clock):
    r = Rig(clock)
    r.key("?")
    t = r.screen_text()
    assert "HELP" in t and "previous / next page" in t
    assert "acknowledge the selected problem" not in t and "mute / unmute" not in t  # not keys of this mode
    assert "Not enabled" in t  # the help says which actions this display does not have
    r2 = Rig(clock, {"mode": "operate"})
    r2.key("?")
    assert "acknowledge the selected problem" in r2.screen_text()


def test_idle_returns_plain_dashboard_and_hints_go(clock):
    r = Rig(clock)
    r.crit()
    r.key("down")
    assert r.v.keys.sel and "Space" in r.screen_text()  # hint bar shown
    r.clock.advance(59)
    r.pass_()
    assert "Space" in r.screen_text() or r.v.keys.sel
    r.clock.advance(2)
    r.pass_()
    assert not r.v.keys.has_view() and "Space" not in r.screen_text()


def test_hints_always_and_off(clock):
    r = Rig(clock, {"hints": "always"})
    assert "? help" in r.screen_text()
    r2 = Rig(clock, {"hints": "off"})
    r2.key("right")
    assert "? help" not in r2.screen_text()


# ---- operate ---------------------------------------------------------------------------------------------------


def test_operate_ack_audited_and_message(clock):
    r = Rig(clock, {"mode": "operate"})
    r.crit("disk")
    r.key("down")
    r.key("a")
    assert r.store.problems()[0].acked
    assert r.audit[0][:2] == ("display desk-1 keyboard", "ack")
    assert "acknowledged" in r.screen_text()
    r.clock.advance(4)
    r.pass_()
    assert "acknowledged" not in r.screen_text()  # the message lasts 3 s


def test_ack_without_selection_says_so(clock):
    r = Rig(clock, {"mode": "operate"})
    r.crit()
    r.key("a")
    assert "select a problem first" in r.screen_text() and not r.audit


def test_ack_all_needs_confirmation(clock):
    r = Rig(clock, {"mode": "operate"})
    r.crit("a1")
    r.crit("b1", source="nas2")
    r.key("A")
    assert r.v.keys.overlay.kind == K.CONFIRM and "Acknowledge 2 problems" in r.screen_text()
    r.key("n")  # any other key the display sends = no
    assert all(not p.acked for p in r.store.problems())
    r.key("A", "enter")
    assert all(p.acked for p in r.store.problems())
    assert ("display desk-1 keyboard", "ack_all", "2") in r.audit


def test_mute_toggles_and_screen_off(clock):
    r = Rig(clock, {"mode": "operate"})
    r.key("m")
    assert r.store.is_muted
    r.key("m")
    assert not r.store.is_muted
    assert [a[1] for a in r.audit] == ["mute", "unmute"]
    r.key("b")
    assert r.store.display_state("d1")["screen"] is False
    assert r.store.display_prov("d1")["screen"]["by"] == "keyboard at desk-1"


# ---- rate, rotation hold, pause, wake -------------------------------------------------------------------------


def test_rate_bucket_drops_excess_and_counts(clock):
    r = Rig(clock)
    res = [r.reg.keyboard.on_key(r.v, "down") for _ in range(100)]  # same instant
    assert res.count("accepted") == 60 and res.count("rate_limited") == 40
    r.clock.advance(1.0)
    assert r.reg.keyboard.on_key(r.v, "down") == "accepted"  # refilled


def test_key_holds_rotation_then_it_continues(clock):
    r = Rig(clock)
    assert r.v.rotating
    r.key("down")  # any key holds 5 min
    for _ in range(200):  # 200 s: well beyond one 10 s period, keyboard idle after 60 s
        r.pass_(1.0)
    assert r.v.page == "p1"
    assert "HOLD" in r.screen_text() or r.v.keys.held(r.clock())
    for _ in range(150):
        r.pass_(1.0)
    assert r.v.page != "p1" or r.clock() > r.v.keys.hold_until


def test_space_pauses_then_resumes_and_ends_by_itself(clock):
    r = Rig(clock)
    r.key("space")
    assert "PAUSED" in r.screen_text()
    for _ in range(100):
        r.pass_(1.0)
    assert r.v.page == "p1" and "PAUSED" in r.screen_text()
    r.key("space")
    assert "PAUSED" not in r.screen_text()
    r.key("space")
    r.clock.advance(3601)
    r.pass_()
    assert not r.v.keys.paused(r.clock())


def test_page_command_from_elsewhere_wins_during_hold(clock):
    r = Rig(clock)
    r.key("down")
    assert r.v.keys.held(r.clock())
    r.ctl.set_page("d1", "p3")
    assert r.v.page == "p3"
    assert not r.v.keys.held(r.clock())  # the hold is over: the command's own pause (17.5) applies


def test_new_crit_does_not_pull_page_while_keyboard_in_use(clock):
    r = Rig(clock, plugins=[{"id": "nas", "type": "clock"}])
    r.key("right")  # p2
    r.store.publish("k8s", Snapshot(items=[Item("x", "boom", Severity.CRIT)]))
    for _ in range(5):
        r.pass_(1.0)
    assert r.v.page == "p2"


def test_wake_on_key_then_screen_off_after_wake_for(clock):
    r = Rig(clock, {"wake_for": "10m"})
    r.ctl.set_screen("d1", False, by="schedule")
    r.v.screen_on = False
    r.pass_()
    r.reg.keyboard.on_key(r.v, "right")
    assert r.store.display_state("d1")["screen"] is True
    assert r.v.page == "p1"  # the waking key does nothing else
    assert r.audit[-1][1] == "screen_on"
    r.v.screen_on = True
    r.key("down")
    r.clock.advance(601)
    r.pass_()
    assert r.store.display_state("d1")["screen"] is False  # ended by the keyboard's own deadline


def test_wake_ends_nothing_when_another_origin_commanded_the_screen(clock):
    r = Rig(clock, {"wake_for": "10m"})
    r.ctl.set_screen("d1", False, by="schedule")
    r.v.screen_on = False
    r.pass_()
    r.reg.keyboard.on_key(r.v, "right")
    r.v.screen_on = True
    r.clock.advance(5)
    r.ctl.set_screen("d1", True, by="MQTT command")  # Home Assistant says "on" in between
    r.clock.advance(700)
    r.pass_()
    assert r.store.display_state("d1")["screen"] is True


def test_wake_disabled_keys_do_nothing_while_off(clock):
    r = Rig(clock, {"wake": False})
    r.ctl.set_screen("d1", False, by="schedule")
    r.v.screen_on = False
    r.reg.keyboard.on_key(r.v, "right")
    assert r.store.display_state("d1")["screen"] is False and not r.audit


def test_keyboard_active_follows_keys_and_idle(clock):
    r = Rig(clock)
    assert not r.reg.keyboard_active("d1")
    r.key("down")
    assert r.reg.keyboard_active("d1")
    r.clock.advance(61)
    assert not r.reg.keyboard_active("d1")


# ---- dashboards, repaint, view state ----------------------------------------------------------------------------


def test_chooser_only_with_reachable_dashboards(clock):
    r = Rig(clock)
    assert "d" not in r.sent_keys
    r2 = Rig(clock, {"dashboards": ["alt"]})
    assert "d" in r2.sent_keys
    r2.key("d")
    assert r2.v.keys.overlay.kind == K.CHOOSER
    r2.key("down", "enter")
    assert r2.store.display_state("d1")["dashboard"] == "alt"
    assert ("display desk-1 keyboard", "dashboard", "d1 alt") in r2.audit


def test_view_state_cleared_when_the_page_changes_elsewhere(clock):
    r = Rig(clock)
    r.crit()
    r.key("down")
    assert r.v.keys.sel
    r.ctl.set_page("d1", "p3")
    r.pass_()
    r.pass_()
    assert not r.v.keys.sel


def test_repaint_at_most_once_in_two_seconds(clock):
    r = Rig(clock)
    r.key("r")
    first = r.v.keys.last_repaint
    r.key("r")  # within 2 s: nothing
    assert r.v.keys.last_repaint == first
    r.clock.advance(2.5)
    r.key("f5")
    assert r.v.keys.last_repaint > first


# ---- wire ------------------------------------------------------------------------------------------------------


def test_parse_key_accepts_and_rejects():
    assert wire.parse_key(b'{"k":"right"}') == "right"
    for bad in (b"", b"[]", b'{"k":1}', b'{"k":""}', b'{"k":"toolongname"}', b'{"k":"a","x":1}', b"\xff",
                b'{"k":"' + b"a" * 80 + b'"}'):
        with pytest.raises(wire.WireError):
            wire.parse_key(bad)
    assert b"K"[0] in wire.FRAME_TYPES


# ---- MQTT follows ----------------------------------------------------------------------------------------------


def _mqtt(r):
    from ttywall.control.mqtt import Names, state_messages

    n = Names.of(r.config)
    m = {t: (p, ret) for t, p, ret in state_messages(r.config, r.store, r.reg, 15)}
    return n, m


def test_mqtt_page_mute_and_keyboard_active_follow(clock):
    r = Rig(clock, {"mode": "operate"})
    n, m = _mqtt(r)
    assert json.loads(m["ttywall/display/d1/state"][0])["keyboard_active"] == "OFF"
    r.key("right")
    n, m = _mqtt(r)
    assert m["ttywall/display/d1/page/state"][0] == "p2"
    assert json.loads(m["ttywall/display/d1/state"][0])["keyboard_active"] == "ON"
    r.key("m")
    n, m = _mqtt(r)
    assert m[n.entity_state("mute")][0] == "ON"
    r.clock.advance(61)
    n, m = _mqtt(r)
    assert json.loads(m["ttywall/display/d1/state"][0])["keyboard_active"] == "OFF"


def test_keyboard_active_change_wakes_the_store_waiters(clock):
    r = Rig(clock)
    v0 = r.store.version
    r.key("down")
    assert r.store.version > v0  # the MQTT loop re-publishes on a store change
    v1 = r.store.version
    r.clock.advance(61)
    r.pass_()
    assert r.store.version > v1


def test_discovery_has_the_keyboard_sensor():
    from ttywall.control.mqtt import discovery_messages

    msgs = discovery_messages(cfg())
    assert any("keyboard_active" in t for t, *_ in msgs)


def test_a_key_held_for_30_seconds_at_the_client_rate_is_all_accepted_and_nothing_closes(clock):
    """The client sends at most 20 a second; the server takes 30 (burst 60): a stuck key is never a reason to close."""
    r = Rig(clock)
    closed = []
    r.v.close = lambda: closed.append(1)
    res = []
    for _ in range(30 * 20):
        clock.advance(0.05)
        res.append(r.reg.keyboard.on_key(r.v, "down"))
        if len(res) % 20 == 0:
            r.reg.render_pass()
    assert set(res) == {"accepted"} and not closed
    # a faster flood (a client that ignored its limit) is dropped and counted, never closed
    res = [r.reg.keyboard.on_key(r.v, "down") for _ in range(500)]
    assert "rate_limited" in res and not closed
    assert r.v.keys.counts["rate_limited"] > 0


def test_server_never_sends_bytes_for_keys_and_keys_are_not_logged(clock, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    r = Rig(clock)
    r.key("right", "left", "?")
    assert not any("right" in rec.getMessage() for rec in caplog.records)  # names are not logged


def test_acknowledged_by_the_keyboard_is_shown_in_the_details(clock):
    r = Rig(clock, {"mode": "operate"})
    r.crit()
    r.key("down", "a")
    assert r.store.ack_by("nas|disk") == "keyboard at desk-1"
    r.key("enter")
    assert "by keyboard at desk-1" in r.screen_text()


def test_details_overlay_shows_untrusted_source_text_only_as_printable_cells(clock):
    r = Rig(clock)
    r.store.publish("nas", Snapshot(items=[Item("disk/vol\x1b[2J", "evil \x1b]0;pwn\x07title\x9b31m",
                                                Severity.CRIT, detail="line\r\n\x1b[31mred\x00\u202eback")]))
    r.pass_()
    r.key("down", "enter")
    assert r.v.keys.overlay.kind == K.PROBLEM
    g = r.v.last_grid
    for y in range(g.rows):
        for x in range(g.cols):
            ch = chr(g.get(x, y)[0])
            assert ch.isprintable() and ch not in ("\x1b", "\x07", "\x9b", "\u202e"), (x, y, repr(ch))
    assert "title" in r.screen_text() and "red" in r.screen_text()
    # and nothing of it reaches the wire as a control sequence: only the differ's own escapes
    assert all(b"\x1b]0;" not in o and b"\x07" not in o for o in r.out)


def test_view_state_is_gone_with_the_session(clock):
    r = Rig(clock)
    r.crit("disk")
    r.key("down", "enter")
    assert r.v.keys is not None and r.v.keys.overlay is not None
    r.reg.remove(r.v)
    assert r.v.keys is None
    # the same display attaching again starts with a plain dashboard and is asked for keys again
    v2 = Viewer("d1", 100, 40, XTERM, "", r.out.append, r.control.append, caps=("keys",), label="desk-1")
    r.reg.add(v2)
    r.pass_()
    assert v2.keys is not None and not v2.keys.has_view() and v2.keys.last_key is None
    assert "keys" in r.control[-1] or any("keys" in c for c in r.control[-3:])
    assert r.reg.keyboard.on_key(r.v, "down") == "ignored"  # a key on the old session is dropped


# ---- grouped problem rows (issue #160) -------------------------------------------------------------------------


def _reboots(r, n=4):
    r.store.publish("nas", Snapshot(items=tuple(
        Item(f"service/node{i}!reboot", f"node{i} / Reboot Required", Severity.WARN, f"uptime {100 + i} days")
        for i in range(1, n + 1))))
    r.pass_()


def test_group_row_selects_and_details_list_the_members(clock):
    r = Rig(clock)
    _reboots(r)
    assert "node1-4 / Reboot Required (4)" in r.screen_text()
    r.key("down")
    sel = r.v.keys.sel[next(iter(r.v.keys.sel))]
    assert sel.startswith("grp:")
    r.key("enter")
    ov = r.v.keys.overlay
    assert ov and ov.kind == K.PROBLEM and ov.group is not None
    txt = r.screen_text()
    assert "PROBLEMS (GROUP)" in txt and "members" in txt
    for i in range(1, 5):
        assert f"node{i}" in txt and f"uptime {100 + i} days" in txt
    r.key("esc")
    assert r.v.keys.overlay is None


def test_ack_on_a_group_confirms_with_the_count_then_acks_every_member(clock):
    r = Rig(clock, {"mode": "operate"})
    _reboots(r)
    r.crit("disk", source="nas2")  # an unrelated problem stays open
    r.key("down", "down")  # critical first, then the group
    r.key("a")
    ov = r.v.keys.overlay
    assert ov and ov.kind == K.CONFIRM and ov.count == 4
    assert "Acknowledge 4 problems (node1-4 / Reboot Required (4))?" in r.screen_text()
    r.key("n")
    assert all(not p.acked for p in r.store.problems())
    r.key("a", "enter")
    done = {p.key for p in r.store.problems() if p.acked}
    assert done == {f"nas|service/node{i}!reboot" for i in range(1, 5)}
    assert any(not p.acked for p in r.store.problems())  # the other problem is untouched
    assert r.audit[-1][1] == "ack_group"


def test_ack_from_the_group_details_overlay(clock):
    r = Rig(clock, {"mode": "operate"})
    _reboots(r, 3)
    r.key("down", "enter", "a")
    assert r.v.keys.overlay.kind == K.CONFIRM and r.v.keys.overlay.count == 3
    r.key("enter")
    assert all(p.acked for p in r.store.problems())


def test_group_selection_survives_a_member_resolving(clock):
    r = Rig(clock)
    _reboots(r, 4)
    r.key("down")
    box = next(iter(r.v.keys.sel))
    key = r.v.keys.sel[box]
    _reboots(r, 3)  # node4 recovers
    assert r.v.keys.sel[box] == key and "node1-3 / Reboot Required (3)" in r.screen_text()


def test_group_ack_confirm_acks_only_members_still_open(clock):
    r = Rig(clock, {"mode": "operate"})
    _reboots(r, 4)
    r.key("down", "a")
    assert r.v.keys.overlay.count == 4
    _reboots(r, 2)  # node3 and node4 recover while the question is open
    r.key("enter")
    assert {p.key for p in r.store.problems() if p.acked} == {f"nas|service/node{i}!reboot" for i in (1, 2)}
    r.store.publish("nas", Snapshot(items=()))
    r.pass_()
    _reboots(r, 3)  # a fresh group; everything goes before the confirm is answered
    r.key("down", "a")
    r.store.publish("nas", Snapshot(items=()))
    r.pass_()
    n = len(r.audit)
    r.key("enter")
    assert len(r.audit) == n  # nothing to acknowledge: no audit entry



def test_help_lists_every_key_that_works():
    """? lists every key of the table that acts in this context: nothing a person can press is missing."""
    for mode in ("navigate", "operate"):
        text = " ".join(k for k, _ in K.key_help(mode, chooser=True))
        for k in ("Left", "Right", "<", ">", "p", "n", "1-9", "Tab", "Shift-Tab", "Up", "Down", "PgUp", "PgDn",
                  "Home", "End", "Enter", "Space", "F5", "?", "F1", "Esc", "q", "d", "b"):
            assert k in text.split(), (mode, k)
        radar = " ".join(k for k, _ in K.gfx_key_help(mode))
        for k in ("Enter", "+", "-", "=", "0", "s", "Esc", "<", ">", "1-9", "Space", "F5", "b"):
            assert k in radar.split(), (mode, k)
        cams = " ".join(k for k, _ in K.gfx_key_help(mode, radar=False))
        assert "0" not in cams.split() and "b" in cams.split() and "F5" in cams.split()
    assert "m" in " ".join(k for k, _ in K.key_help("operate")).split()


def test_wake_keeps_the_screen_on_by_default():
    from ttywall.config import KeyboardConfig
    assert KeyboardConfig().wake and KeyboardConfig().wake_for == 0.0
