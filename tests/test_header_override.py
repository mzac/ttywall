"""Header clock overrides per dashboard and per display (#11)."""

from __future__ import annotations

import pytest

from ttywall.config import ConfigError, build_config
from ttywall.core.dashboards import effective_header


def data(dash=None, disp=None, **general):
    d = {
        "plugins": [{"id": "nas", "type": "clock"}],
        "pages": {"p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
        "dashboards": {"main": {"pages": ["p1"], **({"header": dash} if dash is not None else {})}},
        "displays": {"d1": {"dashboard": "main", **({"header": disp} if disp is not None else {})}},
    }
    if general:
        d["general"] = general
    return d


def test_defaults_come_from_general():
    c = build_config(data(header_clock="left", header_seconds=False))
    assert effective_header(c, {}, "d1") == {"clock": "left", "date": True, "seconds": False, "spinner": False}


def test_display_over_dashboard_over_general():
    c = build_config(data({"clock": "right", "spinner": True, "date": False}, {"clock": "off"}, header_clock="left"))
    assert effective_header(c, {}, "d1") == {"clock": "off", "date": False, "seconds": True, "spinner": True}


def test_runtime_dashboard_override_uses_its_header():
    d = data({"clock": "right"})
    d["dashboards"]["alt"] = {"pages": ["p1"], "header": {"clock": "left"}}
    c = build_config(d)
    assert effective_header(c, {"dashboard": "alt"}, "d1")["clock"] == "left"


@pytest.mark.parametrize("bad", [{"clock": "middle"}, {"seconds": "yes"}, {"colour": 1}])
def test_bad_header_is_refused(bad):
    with pytest.raises(ConfigError):
        build_config(data(bad))
    with pytest.raises(ConfigError):
        build_config(data(None, bad))
