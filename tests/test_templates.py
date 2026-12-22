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
