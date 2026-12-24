"""The incident history API and page (#543): per source and per object, bounded, read role."""
from __future__ import annotations

import pytest

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core.state import Item, Severity, Snapshot


@pytest.fixture
async def ienv():
    e = await build_env(config=build_config({"plugins": [{"id": "k8s1", "type": "clock"}]}))
    await e.login()
    for sev in (Severity.CRIT, Severity.OK, Severity.WARN):
        e.store.publish("k8s1", Snapshot(items=(Item("node/node1", "node1 <b>down\x1b", sev, "d"),)))
        e.store.tick()
        e.clock.advance(600)
    yield e
    await e.client.close()
    e.settings.close()


async def test_sources_objects_and_bounds(ienv):
    st, d = await call(ienv, "get", "incidents")
    assert st == 200 and d["hours"] == 24
    src = d["sources"][0]
    assert src["source"] == "k8s1" and [g["level"] for g in src["segments"]] == ["crit", "warn"]
    assert src["segments"][0]["to"] is not None and src["segments"][1]["to"] is None   # still open
    assert src["uptime"] is None or 0 <= src["uptime"] <= 100
    assert d["incidents_total"] == 2 and d["incidents"][0]["level"] == "warn" and d["incidents"][0]["key"] == "node/node1"
    assert "\x1b" not in d["incidents"][0]["title"]
    st, d = await call(ienv, "get", "incidents?limit=1&hours=744&source=k8s1")
    assert st == 200 and len(d["incidents"]) == 1 and d["incidents_total"] == 2
    for bad in ("hours=0", "hours=745", "hours=x", "limit=2001", "hours=1e3"):
        st, _ = await call(ienv, "get", "incidents?" + bad)
        assert st == 400, bad
    st, _ = await call(ienv, "get", "incidents?source=nope")
    assert st == 404


async def test_page_escapes_and_falls_back(ienv):
    for path in ("/incidents", "/incidents?hours=168&source=k8s1", "/incidents?source=gone"):
        r = await ienv.client.get(path)
        text = await r.text()
        assert r.status == 200 and "node1 &lt;b&gt;down" in text and "<b>down" not in text
    assert 'class="crit"' in text
