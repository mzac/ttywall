"""The message board on a display (#130): banner, targets, display option, dismissing, flashing, widget, goldens at
240x67, 160x45 and 40x8 (``UPDATE_GOLDEN=1`` only for an intended visual change)."""
from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.transport.test_keys import Rig
from tests.transport.test_keys_golden import PROFILES, SIZES, check
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot


def rig(clock=None, cols=100, rows=40, kb=None, **over):
    return Rig(clock or FakeClock(1_800_000_000.0), kb if kb is not None else {"mode": "navigate"}, cols=cols, rows=rows, **over)


def text(r) -> str:
    return r.screen_text()


def test_banner_is_drawn_under_the_header_and_shrinks_the_page(clock):
    r = rig(clock)
    before = text(r).splitlines()
    r.store.messages.post("Dinner is ready", title="Kitchen", severity="info")
    r.pass_()
    rows = text(r).splitlines()
    assert rows[1].strip().startswith("Kitchen") and "Dinner is ready" in rows[2]
    assert rows[0] == before[0] or "TTYWALL" in rows[0]      # the header is still the header
    assert r.v.msg_banner and r.v.msg_banner[0] == "info"


def test_banner_goes_when_the_message_expires(clock):
    r = rig(clock)
    r.store.messages.post("brief", ttl=5)
    r.pass_()
    assert "brief" in text(r)
    r.pass_(6)
    assert "brief" not in text(r) and r.v.msg_banner == ()


def test_targets(clock):
    r = rig(clock)
    r.store.messages.post("for d2", target="display:d2")
    r.store.messages.post("for ops", target="dashboard:alt")
    r.pass_()
    assert "for d2" not in text(r) and "for ops" not in text(r)
    r.store.messages.post("for d1", target="display:d1")
    r.store.messages.post("for main", target="dashboard:main")
    r.pass_()
    assert ("for d1" in text(r)) != ("for main" in text(r))   # one shows, the other waits
    assert r.v.msg_banner[4] == 1                        # the other one waits: "+1 more"


def test_dashboard_target_follows_the_displays_dashboard(clock):
    r = rig(clock)
    r.ctl.set_dashboard("d1", "alt")
    r.pass_()
    r.store.messages.post("for main only", target="dashboard:main")
    r.pass_()
    assert r.v.msg_banner == ()
    r.ctl.set_dashboard("d1", "main")
    r.pass_()
    assert "for main only" in text(r)


def test_x_dismisses_the_shown_banner_then_the_next(clock):
    r = rig(clock)
    r.store.messages.post("first", severity="warn")
    r.store.messages.post("second", severity="crit")
    r.pass_()
    assert r.v.msg_banner[1:3] == ("", "second")
    r.key("x")
    assert r.v.msg_banner[2] == "first"
    r.key("x")
    assert r.v.msg_banner == () and "first" not in text(r)
    assert ("display desk-1 keyboard", "key x", "dismiss message") in r.audit
    assert len(r.store.messages.active()) == 2           # a local note: nothing was deleted
    r.store.messages.post("third")
    r.pass_()
    assert r.v.msg_banner[2] == "third"                  # a new message shows again


def test_escape_dismisses_only_while_a_banner_is_shown(clock):
    r = rig(clock)
    r.store.messages.post("note")
    r.pass_()
    r.key("esc")
    assert r.v.msg_banner == ()
    r.key("esc")                                         # nothing to dismiss: Esc is the page's own again
    assert r.v.page == "p1"


def test_changing_the_page_by_key_dismisses_but_rotation_does_not(clock):
    r = rig(clock)
    r.store.messages.post("note")
    r.pass_()
    r.reg.next_page(r.v)                                 # what the rotation does
    r.pass_()
    assert r.v.msg_banner
    r.key("right")
    assert r.v.msg_banner == ()


def test_x_is_built_in_so_it_cannot_be_a_custom_key():
    from ttywall.core import keyboard as K

    assert "x" in K.key_rules()["reserved"] and K.key_error("x")
    assert "x" in K.keys_for("navigate")


@pytest.mark.parametrize("mode,banner,listed", [("banner", True, True), ("widget-only", False, True), ("off", False, False)])
def test_display_option(clock, mode, banner, listed):
    r = rig(clock)
    from dataclasses import replace

    r.reg.config = r.config = replace(r.config, displays={**r.config.displays, "d1": replace(r.config.displays["d1"], messages=mode)})
    r.store.messages.post("hello")
    r.pass_()
    assert bool(r.v.msg_banner) is banner
    assert bool(r.reg._messages(r.v, clock(), False)[0]) is listed


def test_flashing_follows_the_flash_rules(clock):
    r = rig(clock)
    r.store.messages.post("alarm", severity="crit")
    r.pass_()
    assert r.v.msg_banner[3] is True
    r.store.set_flashing_enabled(False)
    r.pass_()
    assert r.v.msg_banner[3] is False
    r.store.set_flashing_enabled(True)
    r.ctl.store.set_display_state("d1", flash=False)
    r.pass_()
    assert r.v.msg_banner[3] is False                    # this display never flashes
    r.ctl.store.clear_display_state("d1", "flash")
    r.ctl.mute(30)
    r.pass_()
    assert r.v.msg_banner[3] is False                    # muted
    r.ctl.unmute()
    r.pass_(M_FLASH + 1)
    assert r.v.msg_banner[3] is False                    # a message stops flashing after FLASH_FOR


M_FLASH = 300.0


def test_crit_banner_flashes_between_two_phases(clock):
    r = rig(clock)
    r.store.messages.post("alarm", severity="crit")
    r.pass_(0.2)
    a = r.v.last_grid.bg[1 * r.v.cols + 3]
    r.pass_(1.0)
    b = r.v.last_grid.bg[1 * r.v.cols + 3]
    assert a != b


def test_widget_lists_newest_first(clock):
    r = rig(clock)
    page = {"boxes": [{"widget": "messages", "at": [0, 0, 12, 12]}]}
    r.store.pages = {k: page for k in r.store.pages}
    r.store.messages.post("older one", severity="warn")
    clock.advance(30)
    r.store.messages.post("newer one", title="T")
    r.pass_()
    t = text(r)
    box = t[t.index("MESSAGES"):]            # the banner above shows the most severe one; the box lists newest first
    assert box.index("newer one") < box.index("older one") and "WARN" in box and "INFO" in box


def test_hostile_text_cannot_reach_the_screen_raw(clock):
    r = rig(clock)
    r.store.messages.post("a\x1b[2J\x1b]0;x\x07b")
    r.pass_()
    assert all("\x1b" not in line for line in text(r).splitlines())


def test_banner_survives_in_the_text_mirror_grid(clock):
    r = rig(clock)
    r.store.messages.post("mirror me")
    r.pass_()
    assert "mirror me" in "\n".join(r.v.last_grid.text_lines())


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", SIZES)
@pytest.mark.parametrize("sev", ["info", "crit"])
def test_golden_banner(cols, rows, prof, sev):
    clock = FakeClock(1_800_000_000.0)
    r = Rig(clock, {"mode": "navigate", "hints": "always"}, profile=PROFILES[prof], cols=cols, rows=rows)
    r.store.publish("nas", Snapshot(items=(Item("disk", "volume1 degraded", Severity.WARN, "1 of 4 disks failed"),)))
    r.store.messages.post("Change window 22:00 to 23:00: the network may drop for a minute. Back to normal after.",
                          title="Maintenance", severity=sev, flash=False)
    r.store.messages.post("Washing machine done")
    r.pass_()
    check(f"banner_{sev}_{cols}x{rows}_{prof}", r.v.last_grid)


@pytest.mark.parametrize("cols,rows", SIZES)
def test_golden_widget(cols, rows):
    clock = FakeClock(1_800_000_000.0)
    r = Rig(clock, {"mode": "navigate", "hints": "always"}, cols=cols, rows=rows)
    r.store.pages = {k: {"boxes": [{"widget": "messages", "at": [0, 0, 12, 12]}]} for k in r.store.pages}
    r.store.messages.post("Dinner's ready", title="Kitchen")
    clock.advance(60)
    r.store.messages.post("Change window 22:00 to 23:00, expect short network drops", severity="warn")
    r.pass_()
    check(f"widget_{cols}x{rows}", r.v.last_grid)
