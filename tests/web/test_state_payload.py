from __future__ import annotations

from types import SimpleNamespace

from ttywall.config import build_config
from ttywall.core.state import Store
from ttywall.plugin_api import Snapshot
from ttywall.web import api_status


def _ctx():
    st, cfg = Store(), build_config({"displays": {"a": {}}})
    st.register_source("s")
    return SimpleNamespace(store=st, config_getter=lambda: cfg, registry=None, state_cache=None, displays=None,
                           mqtt_status=None)


def test_state_payload_is_shared_per_version_and_expires(monkeypatch):
    ctx = _ctx()
    a = api_status.state_payload(ctx)
    assert api_status.state_payload(ctx) is a  # same version: not built again
    ctx.store.publish("s", Snapshot(items=(), facts={"x": 1}))
    b = api_status.state_payload(ctx)
    assert b is not a  # new version
    assert api_status.state_payload(ctx) is b
    ver, mono, _ = ctx.state_cache
    ctx.state_cache = (ver, mono - api_status.SSE_SHARE_AGE - 1, b)
    assert api_status.state_payload(ctx) is not b  # too old: rebuilt
