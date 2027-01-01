"""board source (#812): the engine (values, undo, limits, import), the schema, widgets (goldens) and the run loop."""
from __future__ import annotations

import asyncio
import json

import jsonschema
import pytest

from tests.plugins.harness import Harness, T0, check_golden, view_of
from ttywall.core import boards as B
from ttywall.plugins import board as P
from ttywall.plugins.base import load_registry, validate_options

OPTIONS = {
    "boards": [{"id": "match", "label": "Match"}],
    "fields": [
        {"board": "match", "id": "home", "label": "Home", "type": "number", "min": 0, "max": 99},
        {"board": "match", "id": "name", "label": "Team name", "type": "text", "max_length": 20},
        {"board": "match", "id": "period", "label": "Period", "type": "choice", "choices": "1st, 2nd, extra"},
        {"board": "match", "id": "ready", "label": "Ready", "type": "list"},
        {"board": "match", "id": "menu", "label": "Menu", "type": "list", "columns": "Dish, Price"},
    ],
}
KEY = "t1/match"


def engine(state=None, saved=None):
    clock = [T0]
    e = B.BoardEngine(lambda: clock[0], state=state, save=None if saved is None else saved.append)
    e.t = clock
    e.configure("t1", B.parse_defs("t1", OPTIONS))
    return e


def value(e, field):
    d = e.get(KEY)
    return e.value(d, d.field_def(field))


def refused(code, fn, *a, **kw):
    with pytest.raises(B.BoardError) as x:
        fn(*a, **kw)
    assert x.value.code == code, x.value.message


def test_registered_and_schema():
    assert "board" in load_registry().names()
    validate_options(P.BoardPlugin, {"id": "t1", "type": "board", **OPTIONS})
    for bad in (
        {"boards": [{"id": "a"}]},  # a board without fields
        {"fields": [{"board": "none", "id": "x"}]},
        {"boards": [{"id": "a"}], "fields": [{"board": "a", "id": "undo"}]},
        {"boards": [{"id": "a"}], "fields": [{"board": "a", "id": "c", "type": "choice"}]},
        {"boards": [{"id": "a"}], "fields": [{"board": "a", "id": "x"}, {"board": "a", "id": "x"}]},
        {"boards": [{"id": "a"}, {"id": "a"}], "fields": [{"board": "a", "id": "x"}]},
        {"boards": [{"id": "a"}], "fields": [{"board": "a", "id": "x", "min": 5, "max": 1}]},
    ):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(P.BoardPlugin, {"id": "t1", "type": "board", **bad})


def test_empty_until_set_and_numbers():
    e = engine()
    assert value(e, "home") is None and value(e, "name") == "" and value(e, "ready") == []
    assert e.row(e.get(KEY))["undo"] == 0
    assert e.command(KEY, "inc", "home")["value"] == 1
    assert e.command(KEY, "inc", "home", 2)["value"] == 3
    assert e.command(KEY, "dec", "home", 10)["value"] == 0  # stops at min
    assert e.command(KEY, "dec", "home")["changed"] is False
    assert e.command(KEY, "set", "home", "12")["value"] == 12
    for bad in ("x", 100, float("nan"), True):
        refused("invalid", e.command, KEY, "set", "home", bad)
    refused("invalid", e.command, KEY, "inc", "name")
    refused("unknown_field", e.command, KEY, "inc", "nope")
    refused("unknown_board", e.command, "t1/nope", "inc", "home")
    refused("invalid", e.command, KEY, "explode", "home")


def test_text_and_choice():
    e = engine()
    assert e.command(KEY, "set", "name", " Red\x1b[31m\nfoxes ")["value"] == "Red [31m foxes"
    refused("invalid", e.command, KEY, "set", "name", "x" * 21)
    assert e.command(KEY, "next", "period")["value"] == "1st"
    assert e.command(KEY, "prev", "period")["value"] == "extra"
    assert e.command(KEY, "inc", "period")["value"] == "1st"
    refused("invalid", e.command, KEY, "set", "period", "3rd")
    assert e.command(KEY, "clear", "period")["value"] is None


def test_lists_and_undo():
    e = engine()
    e.command(KEY, "add", "ready", "47")
    e.command(KEY, "add", "ready", "48")
    e.command(KEY, "add", "menu", ["Soup", "4.50"])
    assert value(e, "menu") == [["Soup", "4.50"]]
    e.command(KEY, "remove", "ready", "47")
    assert value(e, "ready") == [["48"]]
    e.command(KEY, "remove", "ready")
    assert value(e, "ready") == [] and e.command(KEY, "remove", "ready")["changed"] is False
    refused("gone", e.command, KEY, "remove", "menu", ["Tea", "2.00"])  # the whole row: somebody else removed it
    assert e.command(KEY, "remove", "menu", ["Soup", "4.50"])["changed"] and e.command(KEY, "undo")["changed"]
    refused("invalid", e.command, KEY, "add", "menu", ["a", "b", "c"])
    refused("invalid", e.command, KEY, "add", "ready", "")
    e.command(KEY, "reset")
    assert value(e, "menu") == []
    for expect_ready, expect_menu in (([], 1), ([["48"]], 1), ([["47"], ["48"]], 1), ([["47"], ["48"]], 0),
                                      ([["47"]], 0), ([], 0)):
        e.command(KEY, "undo")
        assert value(e, "ready") == expect_ready and len(value(e, "menu")) == expect_menu
    refused("nothing_to_undo", e.command, KEY, "undo")


def test_undo_keeps_at_least_ten_steps():
    e = engine()
    for i in range(30):
        e.command(KEY, "inc", "home")
    assert e.row(e.get(KEY))["undo"] == B.UNDO_STEPS >= 10
    big = "\n".join(f"{i} " + "x" * 100 for i in range(400))
    for i in range(14):  # long replaced lists: trimmed, but never under the minimum
        e.import_rows(KEY, "ready", big + str(i), dry_run=False)
    assert e.row(e.get(KEY))["undo"] >= B.UNDO_MIN


def test_rate_limit_per_origin():
    e = engine()
    for _ in range(B.RATE_COUNT):
        e.command(KEY, "clear", "period", origin="api")  # nothing to change: does not count
    for _ in range(B.RATE_COUNT):
        e.command(KEY, "next", "period", origin="api")
    refused("rate_limited", e.command, KEY, "next", "period", origin="api")
    refused("rate_limited", e.command, KEY, "undo", origin="api")
    e.command(KEY, "next", "period", origin="mqtt")
    e.t[0] += B.RATE_WINDOW + 1
    e.command(KEY, "next", "period", origin="api")


def test_state_survives_and_a_broken_one_starts_empty():
    saved: list = []
    e = engine(saved=saved)
    e.command(KEY, "inc", "home", by="me")
    again = engine(state=json.loads(json.dumps(saved[-1])))
    assert value(again, "home") == 1 and again.row(again.get(KEY))["undo"] == 1
    again.command(KEY, "undo")
    assert value(again, "home") is None
    for broken in ({KEY: 3}, {KEY: {"v": []}}, {KEY: {"v": {"home": "zzz", "menu": 7}, "u": ["x", {"op": "nope"}]}}):
        e2 = engine(state=broken)
        assert value(e2, "home") is None and value(e2, "menu") == []
    refused("nothing_to_undo", e2.command, KEY, "undo")


def test_removed_board_loses_its_values_and_rename_keeps_them():
    saved: list = []
    e = engine(saved=saved)
    e.command(KEY, "inc", "home")
    e.rename_source("t1", "t2")
    assert e.value(e.get("t2/match"), e.get("t2/match").field_def("home")) == 1
    e.forget_source("t2")
    e.configure("t2", B.parse_defs("t2", OPTIONS))
    assert e.row(e.get("t2/match"))["fields"][0]["value"] == 1  # a restart keeps it
    e.configure("t2", [])
    assert saved[-1] == {}


def test_import_preview_and_apply():
    e = engine()
    text = "Dish;Price\nSoup;4,50\n\nBread;\"1;00\"\nToo;many;cells\n"
    d = e.import_rows(KEY, "menu", text)
    assert d["dry_run"] and d["changed"] is False and value(e, "menu") == []
    assert d["rows"] == [["Soup", "4,50"], ["Bread", "1;00"], ["Too", "many"]] and d["read"] == 3 and len(d["notes"]) == 2
    assert e.import_rows(KEY, "menu", text, dry_run=False)["changed"]
    assert e.import_rows(KEY, "menu", "Tea\t2", mode="append", dry_run=False)["after"] == 4
    e.command(KEY, "undo")
    assert len(value(e, "menu")) == 3
    d = e.import_rows(KEY, "ready", "a, b; c\nd")  # one column: each line whole
    assert d["rows"] == [["a, b; c"], ["d"]]
    refused("invalid", e.import_rows, KEY, "home", "1")
    refused("invalid", e.import_rows, KEY, "ready", "\n\n")
    refused("invalid", e.import_rows, KEY, "ready", "x", mode="merge")
    refused("invalid", e.import_rows, KEY, "ready", "x" * (B.MAX_IMPORT + 1))
    refused("full", e.import_rows, KEY, "ready", "x\n" * (B.MAX_ROWS + 1))


def filled():
    e = engine()
    e.command(KEY, "set", "home", 21)
    e.command(KEY, "set", "name", "Red foxes")
    e.command(KEY, "set", "period", "2nd")
    e.import_rows(KEY, "menu", "Soup;4.50\nBread;1.00\nTea;2.00", dry_run=False)
    return e


@pytest.fixture
def view():
    return view_of(P.build_snapshot("t1", filled()), T0)


def test_golden_fields(view):
    check_golden("board_fields", P.FieldsWidget({}), view)


def test_golden_list(view):
    check_golden("board_list", P.ListWidget({"field": "menu"}), view)


def test_golden_nothing_set():
    check_golden("board_fields_empty", P.FieldsWidget({"fields": ["home", "name", "ready"]}),
                 view_of(P.build_snapshot("t1", engine()), T0))


async def test_run_publishes_on_every_change():
    e = B.BoardEngine()
    B.install(e)
    h = Harness(P.BoardPlugin(), OPTIONS, interval=600)
    try:
        h.start()
        await h.until(lambda: h.snaps)
        assert h.last.facts["boards"][0]["fields"][0]["value"] is None and not h.last.items
        e.command(KEY, "inc", "home")
        await h.until(lambda: h.last.facts["boards"][0]["fields"][0]["value"] == 1)
    finally:
        await h.stop()
        B.install(None)
