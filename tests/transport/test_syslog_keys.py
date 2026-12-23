"""Scrolling a syslog tail back with the display's keyboard (#138)."""
from __future__ import annotations

from tests.transport.test_keys import Rig
from ttywall.plugins.syslog import SyslogPlugin

PAGES = {"p1": {"boxes": [{"widget": "log.tail", "at": [0, 0, 12, 12]}]}}


def rig(clock):
    r = Rig(clock, plugins=[{"id": "nas", "type": "clock"}, {"id": "log", "type": "syslog"}], pages=PAGES,
            dashboards={"main": {"pages": ["p1"]}})
    plugin = SyslogPlugin(clock=clock)
    plugin.setup({"allow": ["192.0.2.0/24"], "rate": 10000, "burst": 10000})
    r.store.register_source("log", 30, plugin.widgets)
    r.plugin = plugin
    r.say = lambda *ns: say(r, ns)
    r.say(*range(1, 101))
    return r


def say(r, numbers):
    for n in numbers:
        r.plugin.receiver.receive(f"<13>line {n:03d}".encode(), "192.0.2.1", "udp")
    r.plugin.buffer.commit()
    r.store.publish("log", r.plugin.snapshot(0, 0))
    r.pass_()


def test_tab_and_up_pause_the_tail_and_esc_returns(clock):
    r = rig(clock)
    assert "line 100" in r.screen_text() and "PAUSED" not in r.screen_text()
    r.key("tab")
    r.key("pgup")
    assert "PAUSED +" in r.screen_text() and "line 100" not in r.screen_text()
    before = r.screen_text().count("line ")
    r.say(101, 102)
    assert "line 102" not in r.screen_text() and r.screen_text().count("line ") == before
    r.key("home")
    assert "line 001" in r.screen_text()
    r.key("end")
    assert "line 102" in r.screen_text() and "PAUSED" not in r.screen_text()
    r.key("up")
    assert "PAUSED +1 " in r.screen_text()
    r.key("esc")
    assert "PAUSED" not in r.screen_text() and r.v.keys.focus is not None   # the box keeps the focus


def test_the_idle_timeout_resumes(clock):
    r = rig(clock)
    r.key("tab")
    r.key("pgup")
    assert "PAUSED" in r.screen_text()
    r.clock.advance(r.v.keys.cfg.idle + 1)
    r.reg.keyboard.tick(r.v, r.clock())
    r.pass_()
    r.say(101)
    assert "PAUSED" not in r.screen_text() and "line 101" in r.screen_text()
