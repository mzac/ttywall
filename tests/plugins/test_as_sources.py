"""The S1 plugins as real sources: added through the settings store (as the CLI and the web interface
do), the token stored encrypted and read with ``ctx.secret()``, run by the scheduler, data on the state
store. The secret appears nowhere in clear: database file, export, history, items, facts, status, log."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from tests.plugins.fakes.ha import FakeHA
from tests.plugins.fakes.k8s import FakeK8s
from ttywall.config import ConfigError
from ttywall.core.httpclient import HttpSessions
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.plugins.base import load_registry
from ttywall.settings import SettingsStore
from ttywall.settings.process import ProcessSettings

KEY = "c" * 64


def open_store(d):
    st = SettingsStore.open(ProcessSettings(data_dir=str(d)), env={"TTYWALL_SECRET_KEY": KEY})
    st.use_plugin_registry(load_registry())
    return st


async def run_until(store: Store, sid: str, pred, timeout: float = 8.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not pred(store.view(sid)):
        if asyncio.get_running_loop().time() > end:
            v = store.view(sid)
            raise AssertionError(f"timed out: {v.status.state} {v.status.last_error}")
        await asyncio.sleep(0.02)


def assert_nowhere(secret: str, st: SettingsStore, store: Store, sid: str, caplog, data_dir) -> None:
    blob = b"".join(p.read_bytes() for p in data_dir.rglob("*") if p.is_file())
    assert secret.encode() not in blob
    assert secret not in json.dumps(st.export(), default=str)
    v = store.view(sid)
    assert secret not in repr(v.items) + json.dumps(v.facts, default=str) + str(v.status.last_error)
    assert secret not in caplog.text


async def _run(st: SettingsStore, sid: str, until):
    cfg = st.snapshot()
    store = Store()
    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet(()), http_factory=sessions,
                      secret_factory=cfg.secret_lookup_factory)
    sched.start(cfg.plugins)
    try:
        await run_until(store, sid, until)
    finally:
        await sched.stop()
        await sessions.close()
    return store


async def test_homeassistant_added_as_a_source_with_a_stored_token(dev_tmp, caplog):
    caplog.set_level(logging.DEBUG)
    ha = FakeHA()
    url = await ha.start()
    st = open_store(dev_tmp)
    try:
        # what the form would send: options only; the common ones and the secret are not part of the schema
        st.put_object("plugins", "home", {"id": "home", "type": "homeassistant", "url": url, "interval": 3,
                                          "thresholds": ["sensor.rack_temperature > 25 warn"]})
        with pytest.raises(ConfigError, match="never stored in clear"):
            st.put_object("plugins", "home", {"id": "home", "type": "homeassistant", "url": url, "token": ha.token})
        with pytest.raises(ConfigError, match="unknown option 'label'") as e:
            st.put_object("plugins", "home", {"id": "home", "type": "homeassistant", "url": url, "label": "x"})
        assert ha.token not in str(e.value)
        with pytest.raises(ConfigError, match=r"at unavailable_after \(type\)"):
            st.put_object("plugins", "home", {"id": "home", "type": "homeassistant", "url": url,
                                              "unavailable_after": "synthetic-value-777"})
        st.set_secret("plugins", "home", "token", ha.token)
        store = await _run(st, "home", lambda v: v.status.state is SourceState.FRESH
                           and any(i.key == "entity/sensor.rack_temperature" for i in v.items))
        v = store.view("home")
        rack = next(i for i in v.items if i.key == "entity/sensor.rack_temperature")
        assert rack.severity is Severity.WARN
        assert ha.violations == []
        assert_nowhere(ha.token, st, store, "home", caplog, dev_tmp)
    finally:
        st.close()
        await ha.stop()


async def test_kubernetes_added_as_a_source_with_a_stored_token(dev_tmp, caplog):
    caplog.set_level(logging.DEBUG)
    k8s = FakeK8s()
    url = await k8s.start()
    st = open_store(dev_tmp)
    try:
        st.put_object("plugins", "k8s", {"id": "k8s", "type": "kubernetes", "api_server": url, "interval": 3,
                                         "exclude_namespaces": ["kube-system"]})
        st.set_secret("plugins", "k8s", "token", k8s.token)
        store = await _run(st, "k8s", lambda v: v.status.state is SourceState.FRESH and "nodes/total" in v.facts)
        assert store.view("k8s").facts["nodes/total"] == 3
        assert k8s.violations == [] and all(m == "GET" for m, _p, _q in k8s.requests)
        assert_nowhere(k8s.token, st, store, "k8s", caplog, dev_tmp)
    finally:
        st.close()
        await k8s.stop()


async def test_wrong_stored_token_is_auth_failed(dev_tmp, caplog):
    caplog.set_level(logging.DEBUG)
    k8s = FakeK8s()
    url = await k8s.start()
    st = open_store(dev_tmp)
    wrong = "synthetic-wrong-token-31337"
    try:
        st.put_object("plugins", "k8s", {"id": "k8s", "type": "kubernetes", "api_server": url})
        st.set_secret("plugins", "k8s", "token", wrong)
        store = await _run(st, "k8s", lambda v: v.status.state is SourceState.AUTH_FAILED)
        assert "401" in (store.view("k8s").status.last_error or "")
        assert_nowhere(wrong, st, store, "k8s", caplog, dev_tmp)
    finally:
        st.close()
        await k8s.stop()
