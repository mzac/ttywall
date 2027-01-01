"""A household over MQTT (#825): the board entities exist without the source running, and no name is published when
names are hidden."""
from __future__ import annotations

import json

from tests.render.gfx import household_data as D
from ttywall.config import build_config
from ttywall.control.mqtt import board_messages, discovery_messages, parse_command
from ttywall.core import boards as B


def config():
    return build_config({"plugins": [{"id": "home", "type": "household", **D.OPTIONS}],
                         "pages": {"main": {"graphics": {"scene": "household", "source": "home"}}},
                         "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})


def test_discovery_commands_and_state():
    eng, _ = D.engine()
    B.install(eng)
    cfg = config()
    docs = {t: json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_home_home" in t}
    (select,) = [d for t, d in docs.items() if t.split("/")[1] == "select"]
    assert select["options"] == ["names", "initials", "hidden"]
    assert sum(t.split("/")[1] == "button" and "_done_" in t for t in docs) == 4
    assert not any(n in json.dumps(docs) for n in ("Leo", "Nora", "Maya", "Grandma"))
    c = parse_command(cfg, "ttywall/board/home/home/done/set", "2")
    assert c.value == ("home/home", "done", None, "2")
    (_, payload, _), = board_messages(cfg, eng)
    assert "Maya" in payload
    D.do(eng, "set", "hidden", "privacy")
    (_, payload, _), = board_messages(cfg, eng)
    doc = json.loads(payload)
    assert doc["privacy"] == "hidden" and not any(n in payload for n in ("Leo", "Nora", "Maya", "Sam", "Grandma"))
    B.install(None)
