"""GET /api/v1/problems and POST /api/v1/problems/ack with keys (issue #170: one store pass)."""

from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot


async def test_problems_document_and_keyed_ack(env):
    env.store.publish("a", Snapshot(items=[Item(f"x{i}", f"node{i} down", Severity.CRIT, "boom") for i in range(3)]))
    c = env.client
    r = await c.get("/api/v1/problems")
    assert r.status == 200
    d = await r.json()
    assert set(d) == {"problems", "counts", "muted_until", "flashing_enabled", "now"}
    keys = [p["key"] for p in d["problems"]]
    assert len(keys) == 3 and d["counts"]["unacked"] == 3
    v = env.store.version
    r = await c.post("/api/v1/problems/ack", json={"keys": keys[:2] + [keys[0], "a|gone"]}, headers=env.hdr())
    assert r.status == 200
    assert await r.json() == {"acked": 3, "unknown": ["a|gone"]}
    assert env.store.version == v + 1  # one pass: one bump
    d = await (await c.get("/api/v1/problems")).json()
    assert d["counts"]["acked"] == 2 and d["counts"]["unacked"] == 1
