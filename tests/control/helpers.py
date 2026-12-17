from __future__ import annotations

from types import SimpleNamespace

from ttywall.config import build_config


def make_config(**mqtt_extra):
    mqtt = {"host": "192.0.2.10", "instance": "ttywall", **mqtt_extra}
    return build_config({
        "displays": {"desk-1": {}, "wall.2": {"pages": ["net"]}},
        "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": []},
                  "net": {"grid": {"cols": 12, "rows": 12}, "boxes": []}},
        "mqtt": mqtt,
    })


class FakeRegistry:
    def __init__(self):
        self.v = {}

    def get(self, d):
        return self.v.get(d)

    def add(self, d, **kw):
        base = dict(display_id=d, cols=240, rows=67, page="main", status={}, screen_on=True, rotating=False)
        base.update(kw)
        self.v[d] = SimpleNamespace(**base)
        return self.v[d]


class FakeController:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def f(*a):
            self.calls.append((name, *a))
        return f
