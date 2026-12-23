"""Issue #144: built-in templates with roles (core/templates.py, POST /api/v1/templates/{id}/instantiate)."""

from __future__ import annotations

import pytest
import yaml

from tests.test_example_dashboards import DIR
from ttywall.core import templates as T

ROLES = {"weather": "wx", "station": "wf", "hazards": "hz"}


def test_weather_template_equals_the_example_pages():
    out = T.instantiate(T.get("weather"), ROLES, "example-weather")
    ex = yaml.safe_load((DIR / "weather.yaml").read_text())
    for name, page in out["pages"].items():
        assert page == ex["pages"][name]
    assert list(out["dashboards"]["example-weather"]["pages"]) == ex["dashboards"]["example-weather"]["pages"]


@pytest.mark.parametrize("have", [{"weather"}, {"station"}, {"hazards"}, {"weather", "hazards"}, {"station", "hazards"}])
def test_missing_roles_leave_boxes_and_pages_out(have):
    out = T.instantiate(T.get("weather"), {r: ROLES[r] for r in have}, "t")
    text = yaml.safe_dump(out)
    assert "@" not in text
    for r, sid in ROLES.items():
        assert (f"{sid}." in text or f"source: {sid}" in text) == (r in have)
    for page in out["pages"].values():
        assert page["boxes"]
    assert out["dashboards"]["t"]["pages"] == list(out["pages"])


def test_errors():
    d = T.get("weather")
    with pytest.raises(T.TemplateError):
        T.instantiate(d, {})
    with pytest.raises(T.TemplateError):
        T.instantiate(d, {"nope": "x"})
    with pytest.raises(T.TemplateError):
        T.instantiate(d, ROLES, "bad name")


@pytest.mark.parametrize("have", [{"weather"}, {"station"}, {"weather", "station"}])
def test_graphics_template_with_and_without_each_source(have):
    out = T.instantiate(T.get("weather-graphics"), {r: ROLES[r] for r in have}, "g")
    assert "@" not in yaml.safe_dump(out)
    assert list(out["pages"]) == (["g-dashboard", "g-pro"] if "station" in have else ["g-dashboard"])
    g = out["pages"]["g-dashboard"]["graphics"]
    assert g["source"] == ("wf" if "station" in have else "wx")
    assert g.get("forecast") == ("wx" if "weather" in have else None)
    for page in out["pages"].values():
        cells = [(x, y) for b in page["boxes"] for x in range(b["at"][0], b["at"][0] + b["at"][2])
                 for y in range(b["at"][1], b["at"][1] + b["at"][3])]
        assert len(cells) == len(set(cells))   # a fallback box never lands on the box it stands in for


def _around(**roles):
    out = T.instantiate(T.get("weather"), roles, "t", {"wx": {"air_quality": True}, "plain": {}})
    return {b["widget"]: b for b in out["pages"]["t-around"]["boxes"]}


def test_around_boxes_appear_with_their_sources_and_share_the_row():
    full = _around(weather="wx", station="wf", hazards="hz", indoor="ha/sensor.in", outdoor="ha/sensor.out")
    assert [full[w]["at"] for w in ("sun_arc", "trend", "value")] == [[0, 0, 8, 4], [8, 0, 8, 4], [16, 0, 8, 4]]
    assert [full[w]["at"] for w in ("hz.quakes", "air_quality", "hz.space")] == [[0, 4, 8, 5], [8, 4, 8, 5], [16, 4, 8, 5]]
    assert [v["fact"] for v in full["value"]["options"]["values"]] == ["entity/sensor.in/value", "entity/sensor.out/value"]
    bare = _around(weather="plain", station="wf", hazards="hz")
    assert "value" not in bare and "air_quality" not in bare
    assert [bare[w]["at"][2] for w in ("sun_arc", "trend", "hz.quakes", "hz.space")] == [12, 12, 12, 12]
    indoor = _around(station="wf", indoor="ha/sensor.in")
    assert indoor["value"]["options"]["values"][1] == {"source": "wf", "fact": "temperature", "unit_fact": "temp_unit",
                                                      "label": "Outdoor"}
    with pytest.raises(T.TemplateError):
        T.instantiate(T.get("weather"), {"indoor": "ha"})
