"""Board entities over MQTT (#812): discovery, state, commands; retained commands are ignored."""
from __future__ import annotations

import json

from ttywall.config import build_config
from ttywall.control.mqtt import board_messages, discovery_messages, parse_command
from ttywall.core import boards as B

OPTIONS = {"boards": [{"id": "match", "label": "Match"}],
           "fields": [{"board": "match", "id": "home", "label": "Home", "min": 0},
                      {"board": "match", "id": "name", "label": "Name", "type": "text"},
                      {"board": "match", "id": "period", "label": "Period", "type": "choice", "choices": "1st,2nd"},
                      {"board": "match", "id": "menu", "label": "Menu", "type": "list", "columns": "Dish,Price"}]}


def config():
    return build_config({"plugins": [{"id": "hall", "type": "board", **OPTIONS}], "pages": {"main": {"boxes": []}},
                         "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})


def topic(cfg, entity):
    return f"{cfg.mqtt.get('instance', 'ttywall')}/board/hall/match/{entity}/set"


def test_discovery_and_state():
    cfg = config()
    docs = {t: json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_hall_match" in t}
    kinds = sorted(t.split("/")[1] for t in docs)
    assert kinds.count("number") == 1 and kinds.count("select") == 1 and kinds.count("sensor") == 1
    assert kinds.count("text") == 2 and kinds.count("button") == 5
    assert len({d["unique_id"] for d in docs.values()}) == len(docs)
    e = B.BoardEngine()
    e.configure("hall", B.parse_defs("hall", OPTIONS))
    e.command("hall/match", "add", "menu", ["Soup", "4.50"])
    (_t, payload, retain), = board_messages(cfg, e)
    assert retain and json.loads(payload) == {"home": None, "name": "", "period": None, "menu": 1,
                                              "menu.rows": [["Soup", "4.50"]]}


def test_commands():
    cfg = config()

    def cmd(entity, payload):
        c = parse_command(cfg, topic(cfg, entity), payload)
        return None if c is None else c.value[1:]

    assert cmd("home", "3") == ("set", "home", "3")
    assert cmd("home.up", "PRESS") == ("inc", "home", None)
    assert cmd("home.down", "PRESS") == ("dec", "home", None)
    assert cmd("name.up", "PRESS") is None and cmd("home.up", "1") is None
    assert cmd("period", "2nd") == ("set", "period", "2nd")
    assert cmd("menu.add", "Tea, 2.00") == ("add", "menu", ["Tea", "2.00"])
    assert cmd("menu.add", '["Tea"]') == ("add", "menu", ["Tea"])
    assert cmd("menu.remove", "PRESS") == ("remove", "menu", None)
    assert cmd("undo", "PRESS") == ("undo", None, None) and cmd("reset", "no") is None
    assert cmd("nope", "1") is None
    assert parse_command(cfg, topic(cfg, "home").replace("hall", "other"), "1") is None


def test_scoreboard_entities_and_commands():
    options = {"boards": [{"id": "court", "kind": "scoreboard", "sport": "basketball"}]}
    cfg = build_config({"plugins": [{"id": "hall", "type": "board", **options}], "pages": {"main": {"boxes": []}},
                        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})
    docs = [json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_hall_court" in t]
    names = {d["name"] for d in docs}
    assert {"Clock", "Clock start", "Clock stop", "Clock reset", "Next quarter", "Undo", "Home +", "Guests -"} <= names
    e = B.BoardEngine()
    e.configure("hall", B.parse_defs("hall", options))
    e.command("hall/court", "clock", value="start")
    (_t, payload, _r), = board_messages(cfg, e)
    assert json.loads(payload)["clock"] == "running"

    def cmd(entity, value):
        c = parse_command(cfg, f"ttywall/board/hall/court/{entity}/set", value)
        return None if c is None else c.value[1:]

    assert cmd("clock", "START") == ("clock", None, "start") and cmd("clock", "07:30") == ("clock", None, "07:30")
    assert cmd("clock", "now") is None and cmd("next_period", "PRESS") == ("next_period", None, None)
    assert cmd("home_score.up", "PRESS") == ("inc", "home_score", None)


def test_counter_entities_and_commands():
    options = {"boards": [{"id": "match", "label": "Counter", "kind": "counter"}]}
    cfg = build_config({"plugins": [{"id": "hall", "type": "board", **options}], "pages": {"main": {"boxes": []}},
                        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})
    docs = {t: json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_hall_match" in t}
    assert len({d["unique_id"] for d in docs.values()}) == len(docs)
    assert len({d.get("command_topic", d["unique_id"]) + str(d.get("payload_press")) for d in docs.values()}) == len(docs)
    e = B.BoardEngine()
    e.configure("hall", B.parse_defs("hall", options))

    def cmd(entity, payload):
        c = parse_command(cfg, topic(cfg, entity), payload)
        return None if c is None else c.value[1:]

    assert cmd("order", "PRESS") == ("order", None, None) and cmd("call", "47") == ("call", None, "47")
    assert cmd("collect", "Alex") is None and cmd("call", "0") is None
    e.command("hall/match", "call", None, "47")
    (_t, payload, _r), = board_messages(cfg, e)
    assert json.loads(payload)["called"] == "47"
