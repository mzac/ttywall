"""Today's override of a school day over MQTT (#822): the board entities exist without the source running."""
from __future__ import annotations

import json

from ttywall.config import build_config
from ttywall.control.mqtt import discovery_messages, parse_command, school_plans
from ttywall.core import boards as B
from ttywall.core import schoolday as S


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


def select(cfg):
    return next(json.loads(p) for t, p, _ in discovery_messages(cfg) if "_board_school_today" in t
                and t.split("/")[1] == "select")["options"]


def test_a_pasted_plan_is_offered_before_and_while_the_source_runs():
    cfg = config()
    eng = B.BoardEngine()
    B.install(eng)
    before = school_plans(cfg)
    eng.configure("school", [S.board_def("school", S.build(cfg.plugins[0].raw), "UTC")])
    eng.import_rows("school/today", "timetable", "9:00,10:00,Exam,lesson,Exam day", dry_run=False, by="t", origin="t")
    eng.forget_source("school")                                     # a restart: the rows are there, the source is not
    assert select(cfg) == ["Normal", "Exam day", "No school"]
    assert school_plans(cfg) != before                              # what makes the bridge announce again
    B.install(None)


def test_unusable_options_do_not_stop_the_bridge():
    B.install(None)
    for bad in ({"timezone": "Mars/Base"}, {"periods": ["x"]}):
        assert S.current_def("school", bad, B.engine()) is None
