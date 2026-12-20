"""External plugins: the snapshot schema and validation (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import textwrap
from pathlib import Path

import jsonschema
import pytest

from tests.plugins.fakes.snapshot_http import GOOD, FakeSnapshotHttp
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _snapshot as S
from ttywall.plugins.base import validate_options
from ttywall.plugins.exec import ExecPlugin
from ttywall.plugins.http_snapshot import HttpSnapshotPlugin

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "synthetic-snap-token-0001"


# ---- the schema --------------------------------------------------------------------------------------------------


def test_schema_file_is_current():
    got = json.dumps(S.snapshot_schema(), indent=2) + "\n"
    assert (ROOT / "docs" / "snapshot.schema.json").read_text() == got, "run scripts/snapshot-schema.py"


def test_schema_covers_every_dataclass_field():
    import dataclasses

    from ttywall.core.state import Item, Series, Snapshot

    schema = S.snapshot_schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    for cls, props in ((Snapshot, schema["properties"]), (Item, schema["$defs"]["Item"]["properties"]),
                       (Series, schema["$defs"]["Series"]["properties"])):
        assert {f.name for f in dataclasses.fields(cls)} == set(props), cls.__name__
    assert schema["$defs"]["Item"]["properties"]["severity"]["enum"] == [s.name.lower() for s in Severity]


def test_good_documents_satisfy_schema_and_parser():
    v = jsonschema.Draft202012Validator(S.snapshot_schema())
    docs = [GOOD, {}, {"items": [], "partial": True, "removed": ["a/b"]},
            {"series": [{"name": "wan.rx", "unit": "ms", "points": [[1.0, 2.0], [3, 4]]}]}]
    for d in docs:
        v.validate(d)
        S.parse_snapshot(d)


@pytest.mark.parametrize("doc", [
    [], {"items": "x"}, {"items": [{"title": "no key"}]}, {"items": [{"key": "a/b", "severity": "fatal"}]},
    {"items": [{"key": "a/b", "extra": 1}]}, {"extra": 1}, {"facts": {"a": {"nested": 1}}},
    {"facts": {"a": [1, "x"]}}, {"partial": "yes"}, {"items": [{"key": "a/b", "since": "now"}]},
    {"items": [{"key": "a/b", "labels": {"x": 1}}]},
])
def test_bad_documents_are_refused_by_both(doc):
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(S.snapshot_schema()).validate(doc)
    with pytest.raises(ValueError):
        S.parse_snapshot(doc)


def test_limits_and_sanitising():
    too_many = {"items": [{"key": f"k/{i}"} for i in range(S.MAX_ITEMS + 1)]}
    with pytest.raises(ValueError, match="at most"):
        S.parse_snapshot(too_many)
    with pytest.raises(ValueError, match="used twice"):
        S.parse_snapshot({"items": [{"key": "a/b"}, {"key": "a/b"}]})
    with pytest.raises(ValueError):
        S.parse_snapshot({"items": [{"key": "k" * (S.MAX_KEY + 1)}]})
    with pytest.raises(ValueError):
        S.parse_snapshot({"items": [{"key": "a/\x1b[2J"}]})
    with pytest.raises(ValueError):
        S.parse_snapshot({"facts": {f"f{i}": 1 for i in range(S.MAX_FACTS + 1)}})
    with pytest.raises(ValueError):
        S.parse_snapshot({"facts": {"x": float("nan")}})
    snap = S.parse_snapshot({"items": [{"key": "a/b", "title": "t\x1b[31mred\x07\nline", "detail": "d" * 1000,
                                         "labels": {"k": "v\x00" + "x" * 500}}], "facts": {"s": "a\x1bb" * 400}})
    i = snap.items[0]
    assert i.title == "t [31mred  line" and len(i.detail) == S.MAX_DETAIL and len(i.labels["k"]) <= S.MAX_LABEL_VALUE
    assert all(c.isprintable() for c in i.title + i.detail + i.labels["k"] + snap.facts["s"])
    assert len(snap.facts["s"]) <= S.MAX_TEXT_FACT


def test_huge_numbers_are_refused_not_crashing():
    for doc in ({"facts": {"x": 10 ** 400}}, {"items": [{"key": "a/b", "since": 10 ** 400}]},
                {"series": [{"name": "s", "points": [[1, 10 ** 400]]}]}):
        with pytest.raises(ValueError):
            S.parse_snapshot(doc)


def test_error_text_does_not_quote_values():
    with pytest.raises(ValueError) as e:
        S.parse_snapshot({"items": [{"key": "a/b", "severity": "SECRET-MARKER"}]})
    assert "SECRET-MARKER" not in str(e.value)


# ---- the table widget --------------------------------------------------------------------------------------------


def test_table_widget_empty_and_options():
    from ttywall.core.state import Snapshot

    jsonschema.Draft202012Validator.check_schema(S.TableWidget.options_schema)
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX

    assert "no data" in render(S.TableWidget(), view_of(Snapshot()), 40, 8, LINUX)
    ok_only = S.parse_snapshot({"items": [{"key": "a/b"}]})
    assert "no problems" in render(S.TableWidget({"problems_only": True}), view_of(ok_only), 40, 8, LINUX)
