"""#151: webhooks over HTTP: create (secret once), deliver, signature, limits, audit, read-only, file-managed."""
from __future__ import annotations

import hashlib
import hmac
import json

from tests.web.conftest import env  # noqa: F401
from tests.web.test_m11 import PAGE, wenv, call  # noqa: F401
from ttywall.core import webhooks as W

RULES = [{"name": "person", "when": ['alarm.triggers[*].key == "person"'], "do": {"page": "cam"}, "for": "2m",
          "displays": ["desk"]}]
BODY = {"alarm": {"triggers": [{"key": "person", "device": "AABBCCDDEEFF"}]}}


async def setup(e):
    assert (await call(e, "put", "pages/cam", PAGE))[0] == 201
    e.settings.put_object("display_configs", "desk", {}, actor="t")
    await e.ctx.reapply("t")


async def make(e, **extra):
    await setup(e)
    st, d = await call(e, "put", "webhooks/protect", {"title": "Protect", "rules": RULES, **extra})
    assert st == 201, d
    return d


async def deliver(e, url, body=BODY, **kw):
    return await e.client.post(url, json=body, **kw)


async def test_create_shows_secret_once_and_stores_only_a_hash(wenv):
    e = wenv
    d = await make(e)
    secret = d["secret"]
    assert d["url"] == f"/api/v1/hooks/protect/{secret}" and len(secret) >= 30
    st, lst = await call(e, "get", "webhooks")
    blob = json.dumps(lst)
    assert secret not in blob and "secret_sha256" not in blob
    assert lst["webhooks"][0]["has_secret"] is True and "alertmanager" in lst["presets"]
    row = e.settings.get_object("webhooks", "protect")
    assert row.doc["secret_sha256"] == hashlib.sha256(secret.encode()).hexdigest()
    st, d2 = await call(e, "put", "webhooks/protect", {"title": "Protect 2", "rules": RULES})
    assert st == 200 and "secret" not in d2
    assert e.settings.get_object("webhooks", "protect").doc["secret_sha256"] == row.doc["secret_sha256"]
    assert (await call(e, "put", "webhooks/x", {"secret_sha256": "0" * 64, "rules": []}))[0] == 422


async def test_delivery_changes_the_page_and_audits_the_origin(wenv):
    e = wenv
    d = await make(e)
    r = await deliver(e, d["url"], headers={})  # no session header, no csrf: a plain sender
    assert r.status == 200 and await r.json() == {"ok": True, "matched": 1}
    assert e.store.display_state("desk").get("page") == "cam"
    assert e.store.display_prov("desk")["page"]["by"] == "webhook protect"
    row = e.settings.db.one("SELECT actor, action, target FROM audit WHERE action='webhook_fire'")
    assert row["actor"] == "webhook protect" and "SECRET" not in (row["target"] or "")
    r = await deliver(e, d["url"], {"alarm": {"triggers": []}})
    assert (await r.json())["matched"] == 0
    _, lst = await call(e, "get", "webhooks")
    assert [x["result"] for x in lst["webhooks"][0]["deliveries"]] == ["no_match", "ok"]
    text = await (await e.client.get("/metrics")).text()
    assert 'ttywall_webhook_deliveries_total{hook="protect",result="ok"} 1' in text


async def test_wrong_secret_404_regenerate_and_old_url_dies(wenv):
    e = wenv
    d = await make(e)
    assert (await deliver(e, "/api/v1/hooks/protect/wrong")).status == 404
    assert (await deliver(e, "/api/v1/hooks/ghost/wrong")).status == 404
    st, n = await call(e, "post", "webhooks/protect/regenerate", {})
    assert st == 200 and n["secret"] != d["secret"]
    assert (await deliver(e, d["url"])).status == 404
    assert (await deliver(e, n["url"])).status == 200


async def test_body_cap_and_json_only_and_no_echo(wenv):
    e = wenv
    d = await make(e)
    r = await e.client.post(d["url"], data=b'{"a": "' + b"x" * 70000 + b'"}', headers={"Content-Type": "application/json"})
    assert r.status == 413
    r = await e.client.post(d["url"], data=b"hello SECRET-WORDS", headers={"Content-Type": "text/plain"})
    assert r.status == 400 and "SECRET-WORDS" not in await r.text()
    r = await e.client.post(d["url"], data=json.dumps(BODY), headers={"Content-Type": "text/plain"})
    assert r.status == 200  # senders that cannot set the content type


async def test_signature_header(wenv):
    e = wenv
    d = await make(e)
    st, s = await call(e, "put", "webhooks/protect/signing-secret", {"value": "shared-key-123"})
    assert st == 200 and "signing_secret" not in s
    raw = json.dumps(BODY).encode()
    h = {"Content-Type": "application/json"}
    assert (await e.client.post(d["url"], data=raw, headers=h)).status == 401
    sig = "sha256=" + hmac.new(b"shared-key-123", raw, hashlib.sha256).hexdigest()
    assert (await e.client.post(d["url"], data=raw, headers={**h, "X-Ttywall-Signature": sig})).status == 200
    assert "shared-key-123" not in json.dumps((await call(e, "get", "webhooks"))[1])
    assert (await call(e, "delete", "webhooks/protect/signing-secret"))[0] == 200
    assert (await e.client.post(d["url"], data=raw, headers=h)).status == 200


async def test_ip_allow_list_and_rate_limit(wenv):
    e = wenv
    d = await make(e, allow_ips=["198.51.100.0/24"], rate=2)
    assert (await deliver(e, d["url"])).status == 403  # the test client connects from 127.0.0.1
    await call(e, "put", "webhooks/protect", {"rules": RULES, "allow_ips": ["127.0.0.0/8"], "rate": 2})
    assert (await deliver(e, d["url"])).status == 200
    assert (await deliver(e, d["url"])).status == 200
    r = await deliver(e, d["url"])
    assert r.status == 429 and r.headers["Retry-After"]


async def test_deliveries_work_when_configuration_is_read_only(wenv):
    e = wenv
    d = await make(e)
    e.ctx.readonly = True
    assert (await deliver(e, d["url"])).status == 200
    assert (await call(e, "put", "webhooks/protect", {"rules": RULES}))[0] == 409
    assert (await call(e, "post", "webhooks/protect/regenerate", {}))[0] == 409


async def test_validation_refuses_bad_rules_and_unknown_page(wenv):
    e = wenv
    await setup(e)
    st, d = await call(e, "put", "webhooks/bad", {"rules": [{"when": "a ==", "do": {"page": "cam"}}]})
    assert st == 422 and "when" in d["error"]["message"]
    st, d = await call(e, "put", "webhooks/bad", {"rules": [{"when": "a == 1", "do": {"page": "nowhere"}}]})
    assert st == 422 and d["error"]["field"] == "rules.0.do.page"
    assert (await call(e, "put", "webhooks/bad", {"rules": [], "evil": 1}))[0] == 422


async def test_test_endpoint_dry_run_and_run(wenv):
    e = wenv
    await make(e)
    st, d = await call(e, "post", "webhooks/protect/test", {"body": BODY})
    assert st == 200 and d["run"] is False and d["matched"][0]["actions"] == ["would page"]
    assert e.store.display_state("desk").get("page") is None
    st, d = await call(e, "post", "webhooks/protect/test", {"body": BODY, "run": True})
    assert d["run"] is True and e.store.display_state("desk").get("page") == "cam"
    assert (await call(e, "post", "webhooks/protect/test", {"body": 3}))[0] == 422


async def test_roles_and_file_managed(wenv):
    e = wenv
    d = await make(e)
    e.add_user("v1", "viewer", "viewer-password-1")
    tok = e.add_token("control")
    import aiohttp

    async with aiohttp.ClientSession() as c:
        r = await c.get(e.origin + "/api/v1/webhooks", headers={"Authorization": f"Bearer {tok}"})
        assert r.status == 403
    # a bootstrap-file hook is locked in the API
    e.settings.import_bootstrap({"webhooks": {"filehook": {"secret_sha256": "a" * 64, "rules": []}}})
    await e.ctx.reapply("t")
    st, _ = await call(e, "put", "webhooks/filehook", {"rules": []})
    assert st == 409
    assert (await call(e, "delete", "webhooks/filehook"))[0] == 409
    st, ex = await call(e, "get", "config/export")
    assert st == 200


async def test_admin_routes_need_a_login_but_the_delivery_does_not(wenv):
    import aiohttp

    e = wenv
    d = await make(e)
    async with aiohttp.ClientSession() as c:
        assert (await c.get(e.origin + "/api/v1/webhooks")).status == 401
        assert (await c.put(e.origin + "/api/v1/webhooks/protect", json={"rules": []})).status == 401
        assert (await c.post(e.origin + d["url"], json=BODY)).status == 200


async def test_large_chunked_body_is_read_whole_and_cross_site_sender_is_accepted(wenv):
    """A body bigger than one network read arrives whole (not cut to the first chunk), with no Content-Length too; a
    sender that sets Origin is not a browser form: the secret in the URL is the credential."""
    e = wenv
    d = await make(e)
    big = {**BODY, "pad": "x" * 40000}

    async def chunks():
        raw = json.dumps(big).encode()
        for i in range(0, len(raw), 4096):
            yield raw[i:i + 4096]

    r = await e.client.post(d["url"], data=chunks())
    assert r.status == 200 and (await r.json())["matched"] == 1
    r = await deliver(e, d["url"], headers={"Origin": "https://sender.example.net", "Sec-Fetch-Site": "cross-site"})
    assert r.status == 200


async def test_delete_drops_the_signing_secret(wenv):
    e = wenv
    await make(e)
    assert (await call(e, "put", "webhooks/protect/signing-secret", {"value": "s3cret-value"}))[0] == 200
    assert (await call(e, "delete", "webhooks/protect", None))[0] == 200
    assert e.settings.secret_names("webhooks", "protect") == []
