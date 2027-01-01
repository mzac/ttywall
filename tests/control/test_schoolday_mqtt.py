"""Today's override of a school day over MQTT (#822): the board entities exist without the source running."""
from __future__ import annotations

import json

from ttywall.config import build_config
from ttywall.control.mqtt import discovery_messages, parse_command
from ttywall.core import boards as B


def config():
    return build_config({"plugins": [{"id": "school", "type": "schoolday", "plans": [{"id": "n", "label": "Normal"}]}],
                         "pages": {"main": {"graphics": {"scene": "schoolday", "source": "school"}}},
                         "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})


def test_discovery_and_commands():
    B.install(None)
    cfg = config()
    docs = {t: json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_school_today" in t}
    (select,) = [d for t, d in docs.items() if t.split("/")[1] == "select"]
    assert select["options"] == ["Normal", "No school"]
    c = parse_command(cfg, "ttywall/board/school/today/plan/set", "No school")
    assert c.value == ("school/today", "set", "plan", "No school")
