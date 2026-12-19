"""The settings-derived /metrics series and the optional bearer token (docs/architecture.md 3.10)."""

from __future__ import annotations

import os

from aiohttp.test_utils import TestClient, TestServer

from tests.web.conftest import build_env


def _line(text: str, prefix: str) -> str | None:
    return next((ln for ln in text.splitlines() if ln.startswith(prefix)), None)


async def test_new_series(tmp_path):
    e = await build_env(data_dir=str(tmp_path))
    try:
        await e.login()
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"})
        assert r.status == 401
        anon = TestClient(TestServer(e.app))
        await anon.start_server()
        await anon.get("/api/v1/state", headers={"Authorization": "Bearer nope"})
        await anon.close()
        bdir = tmp_path / "backups"
        bdir.mkdir()
        f = bdir / "ttywall-backup-20260101T000000Z-scheduled.zip"
        f.write_bytes(b"x")
        pre = bdir / "ttywall-backup-20260102T000000Z-premigration.zip"
        pre.write_bytes(b"x")
        os.utime(f, (1_700_000_000, 1_700_000_000))
        os.utime(pre, (1_800_000_000, 1_800_000_000))
        text = await (await e.client.get("/metrics")).text()
        assert _line(text, "ttywall_config_revision ")
        assert _line(text, "ttywall_secrets_undecryptable 0")
        assert _line(text, "ttywall_pairing_requests 0")
        assert _line(text, 'ttywall_auth_failures_total{kind="login"} 1')
        assert _line(text, 'ttywall_auth_failures_total{kind="token"} 1')
        assert _line(text, 'ttywall_auth_failures_total{kind="display_key"} 0')
        assert _line(text, "ttywall_backup_last_success_timestamp_seconds 1700000000")  # premigration ignored
    finally:
        await e.client.close()
        e.settings.close()


async def test_metrics_token(env):
    assert (await env.client.get("/metrics")).status == 200  # open by default
    r = await env.client.put("/api/v1/settings/general", headers=env.hdr(),
                             json={"settings": {}, "secrets": {"metrics_token": "s3cret-scrape-token"}})
    assert r.status == 200, await r.text()
    body = await r.json()
    assert "s3cret-scrape-token" not in str(body) and body["secrets"][0]["name"] == "metrics_token"
    assert (await env.client.get("/metrics")).status == 401
    assert (await env.client.get("/metrics", headers={"Authorization": "Bearer wrong"})).status == 401
    ok = await env.client.get("/metrics", headers={"Authorization": "Bearer s3cret-scrape-token"})
    assert ok.status == 200 and "ttywall_build_info" in await ok.text()
    assert 'ttywall_auth_failures_total{kind="metrics_token"} 2' in await (
        await env.client.get("/metrics", headers={"Authorization": "Bearer s3cret-scrape-token"})).text()
    # probes stay open
    assert (await env.client.get("/livez")).status == 200 and (await env.client.get("/readyz")).status == 200
    # removing it opens /metrics again
    r = await env.client.delete("/api/v1/settings/general/secrets/metrics_token", headers=env.hdr())
    assert r.status == 200
    assert (await env.client.get("/metrics")).status == 200


async def test_metrics_token_rules(env):
    for bad in ("short", "has a space in it ok", "x" * 513):
        r = await env.client.put("/api/v1/settings/general", headers=env.hdr(),
                                 json={"settings": {}, "secrets": {"metrics_token": bad}})
        assert r.status == 422, bad
    assert (await env.client.get("/metrics")).status == 200  # nothing was stored
    r = await env.client.put("/api/v1/settings/general", headers=env.hdr(),
                             json={"settings": {}, "secrets": {"metrics_token": "0123456789abcdef"}})
    assert r.status == 200
    # saving the general form again with every field blank keeps the token (no DELETE of the section)
    r = await env.client.put("/api/v1/settings/general", headers=env.hdr(), json={"settings": {}})
    assert r.status == 200 and [s["name"] for s in (await r.json())["secrets"]] == ["metrics_token"]
    assert (await env.client.get("/metrics")).status == 401
    ok = await env.client.get("/metrics", headers={"Authorization": "bearer  0123456789abcdef "})
    assert ok.status == 200
