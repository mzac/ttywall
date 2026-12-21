"""Issue #66: an exec source needs TTYWALL_ALLOW_EXEC=1 to be added or changed in the web interface, but one already
stored never stops the configuration from loading (the source fails at start instead)."""

from __future__ import annotations

from tests.web.test_m10 import put, wenv  # noqa: F401  (fixture)

DOC = {"id": "cmd", "type": "exec", "command": ["/bin/true"]}


async def test_web_refuses_exec_when_off(wenv, monkeypatch):  # noqa: F811
    e = wenv
    monkeypatch.delenv("TTYWALL_ALLOW_EXEC", raising=False)
    r = await e.client.post("/api/v1/plugins", headers=e.hdr(),
                            json={"id": "cmd", "type": "exec", "config": {"command": ["/bin/true"]}})
    assert r.status == 422
    assert "TTYWALL_ALLOW_EXEC" in (await r.json())["error"]["message"]
    assert e.settings.get_object("plugins", "cmd") is None
    r = await e.client.post("/api/v1/config/import", headers=e.hdr(),
                            json={"yaml": "plugins:\n  - id: cmd\n    type: exec\n    command: [/bin/true]\n"})
    assert r.status == 422
    assert e.settings.get_object("plugins", "cmd") is None


async def test_stored_exec_does_not_break_the_configuration(wenv, monkeypatch):  # noqa: F811
    e = wenv
    monkeypatch.setenv("TTYWALL_ALLOW_EXEC", "1")
    r = await e.client.post("/api/v1/plugins", headers=e.hdr(),
                            json={"id": "cmd", "type": "exec", "config": {"command": ["/bin/true"]}})
    assert r.status == 201
    monkeypatch.delenv("TTYWALL_ALLOW_EXEC")
    cfg = e.settings.snapshot()  # a server started without the variable still loads its configuration
    assert any(p.id == "cmd" for p in cfg.plugins)
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")  # other writes still work
    r = await e.client.patch("/api/v1/plugins/cmd", headers=e.hdr(), json={"enabled": False})  # switching: allowed
    assert r.status == 200
    r = await e.client.put("/api/v1/plugins/cmd", headers=e.hdr(),  # the same document saved again: allowed
                           json={"config": {"command": ["/bin/true"]}})
    assert r.status == 200
    r = await e.client.put("/api/v1/plugins/cmd", headers=e.hdr(), json={"config": {"command": ["/bin/false"]}})
    assert r.status == 422
    assert e.settings.get_object("plugins", "cmd").doc["command"] == ["/bin/true"]


QUEUES = [f"q{n} | | is:issue" for n in range(10)]


async def test_github_anonymous_search_budget_at_save_time(wenv):  # noqa: F811
    """Issue #540: without a token GitHub allows fewer searches a minute; the save says so, a token lifts it."""
    e = wenv
    cfg = {"queues": QUEUES[:5], "interval": "60s"}  # 5 a minute: fine anonymously
    r = await e.client.post("/api/v1/plugins", headers=e.hdr(), json={"id": "gh", "type": "github", "config": cfg})
    assert r.status == 201
    cfg = {"queues": QUEUES, "interval": "60s"}  # 10 a minute: too many without a token
    r = await e.client.put("/api/v1/plugins/gh", headers=e.hdr(), json={"config": cfg})
    assert r.status == 422 and "without a token" in (await r.json())["error"]["message"]
    r = await e.client.put("/api/v1/plugins/gh", headers=e.hdr(), json={"config": cfg, "secrets": {"token": "t0k"}})
    assert r.status == 200
