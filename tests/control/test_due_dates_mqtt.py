"""Due dates over MQTT (#993): the board entities exist without the source running, "done" goes by name."""
from __future__ import annotations

import json

from tests.render.gfx import duedates_data as D
from ttywall.config import build_config
from ttywall.control.mqtt import board_messages, discovery_messages, parse_command
from ttywall.core import boards as B


def test_discovery_commands_and_state():
    eng, _ = D.engine()
    B.install(eng)
    cfg = build_config({"plugins": [{"id": "due", "type": "due_dates", **D.OPTIONS}],
                        "pages": {"main": {"boxes": [{"widget": "due.list", "at": [0, 0, 12, 12]}]}},
                        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})
    docs = {t: json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_due_dates" in t}
    assert any(t.split("/")[1] == "text" and d["command_topic"] == "ttywall/board/due/dates/done/set"
               for t, d in docs.items())
    c = parse_command(cfg, "ttywall/board/due/dates/done/set", "Balance 3 calibration")
    assert c.value == ("due/dates", "done", None, "Balance 3 calibration")
    assert parse_command(cfg, "ttywall/board/due/dates/done/set", "") is None
    c = parse_command(cfg, "ttywall/board/due/dates/items.add/set", "Car,2027-08-01,2y")
    assert c.value == ("due/dates", "add", "items", ["Car", "2027-08-01", "2y", "", ""])
    eng.command(*c.value[:3], c.value[3])
    (_, payload, _), = board_messages(cfg, eng)
    assert json.loads(payload)["items"] == 1
    B.install(None)
