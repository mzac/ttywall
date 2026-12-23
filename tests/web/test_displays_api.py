"""Display API on the web app: pairing window, requests, approve/deny, keys (hashed), the client download."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

import markupsafe
import pytest

from tests.web.conftest import build_env
from ttywall.transport.pairing import KEY_RE, hash_key

HTTPS = {"X-Forwarded-Proto": "https"}


@pytest.fixture
async def denv(tmp_path):
    e = await build_env(data_dir=str(tmp_path / "data"), trusted=("127.0.0.1",))
    await e.login()
    yield e
    await e.client.close()
    e.settings.close()


async def start(env, name="desk-1", headers=HTTPS):
    r = await env.client.post("/api/v1/pair/start", json={"name": name, "hostname": "pi", "cols": 80, "rows": 24}, headers=headers)
    return r.status, await r.json()


async def test_pairing_needs_an_open_window_and_tls(denv):
    st, doc = await start(denv, headers={})
    assert st == 403 and doc["error"]["code"] == "plaintext_refused"
    st, doc = await start(denv)
    assert st == 403 and doc["error"]["code"] == "pairing_closed"
    r = await denv.client.post("/api/v1/pairing/window", json={"open": True}, headers=denv.hdr())
    assert r.status == 200 and (await r.json())["window"]["open"] is True
    st, doc = await start(denv)
    assert st == 200 and re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", doc["code"])
    # closing the window forgets what was waiting
    await denv.client.post("/api/v1/pairing/window", json={"open": False}, headers=denv.hdr())
    assert (await (await denv.client.get("/api/v1/pairing/requests")).json())["requests"] == []


async def test_window_expires_after_ten_minutes(denv):
    await denv.client.post("/api/v1/pairing/window", json={"open": True}, headers=denv.hdr())
    denv.clock.advance(601)
    assert (await start(denv))[1]["error"]["code"] == "pairing_closed"


async def test_approve_issues_the_key_once_and_stores_only_its_hash(denv):
    await denv.client.post("/api/v1/pairing/window", json={"open": True}, headers=denv.hdr())
    _, doc = await start(denv)
    pid, token = doc["pairing_id"], doc["poll_token"]
    poll = lambda: denv.client.post("/api/v1/pair/poll", json={"pairing_id": pid, "poll_token": token}, headers=HTTPS)
    assert (await (await poll()).json())["status"] == "pending"
    wrong = await denv.client.post("/api/v1/pair/poll", json={"pairing_id": pid, "poll_token": "x" * 20}, headers=HTTPS)
    assert (await wrong.json()) == {"status": "expired"}  # an unknown id and a wrong token look the same
    reqs = (await (await denv.client.get("/api/v1/pairing/requests")).json())["requests"]
    assert reqs[0]["code"] == doc["code"] and "poll_token" not in str(reqs)
    r = await denv.client.post(f"/api/v1/pairing/requests/{pid}/approve", json={"name": "Desk 1"}, headers=denv.hdr())
    assert r.status == 400  # the name must be a slug-like name
    r = await denv.client.post(f"/api/v1/pairing/requests/{pid}/approve", json={"name": "desk-1"}, headers=denv.hdr())
    assert r.status == 200
    got = await (await poll()).json()
    key = got["api_key"]
    assert got["status"] == "approved" and KEY_RE.match(key)
    # the key is handed over once; afterwards the request is gone
    assert await (await poll()).json() == {"status": "expired"}
    # stored hashed, never returned by the admin API
    row = denv.settings.db.query("SELECT key_hash FROM displays WHERE id = ?", ("desk-1",))[0]
    assert tuple(row)[0] == hash_key(key)
    for path in ("/api/v1/displays", "/api/v1/displays/desk-1", "/api/v1/pairing/requests", "/api/v1/audit", "/api/v1/system/info"):
        resp = await denv.client.get(path)
        assert key not in await resp.text(), path
    assert hash_key(key) == hashlib.sha256(key.encode()).hexdigest()


async def test_deny_and_rate_limits(denv):
    await denv.client.post("/api/v1/pairing/window", json={"open": True}, headers=denv.hdr())
    _, doc = await start(denv)
    r = await denv.client.post(f"/api/v1/pairing/requests/{doc['pairing_id']}/deny", headers=denv.hdr())
    assert r.status == 200
    poll = await denv.client.post("/api/v1/pair/poll", json={"pairing_id": doc["pairing_id"], "poll_token": doc["poll_token"]}, headers=HTTPS)
    assert (await poll.json())["status"] == "denied"
    codes = []
    for i in range(12):
        s, d = await start(denv, name=f"d{i}")
        codes.append(s)
    assert 429 in codes  # per-address limit


async def test_create_key_to_paste_revoke_and_delete(denv):
    r = await denv.client.post("/api/v1/displays", json={"name": "kitchen"}, headers=denv.hdr())
    assert r.status in (200, 201)
    doc = await r.json()
    key = doc["api_key"]
    assert KEY_RE.match(key)
    listing = await (await denv.client.get("/api/v1/displays")).json()
    assert "kitchen" in [d["name"] for d in listing["displays"]] and key not in str(listing)
    assert denv.ctx.displays.authenticate(key) is not None
    r = await denv.client.delete("/api/v1/displays/kitchen/key", headers=denv.hdr())
    assert r.status == 200 and denv.ctx.displays.authenticate(key) is None
    did = doc.get("id") or "kitchen"
    denv.ctx.store.set_display_state(did, page="x", by="web")
    r = await denv.client.delete("/api/v1/displays/kitchen", headers=denv.hdr())
    assert r.status == 200
    assert "kitchen" not in [d["name"] for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"]]
    assert denv.ctx.store.display_state(did) == {}


async def test_display_admin_routes_need_admin(denv):
    denv.add_user("viewer", "viewer", "viewer-password-1")
    r = await denv.client.post("/api/v1/auth/logout", headers=denv.hdr())
    await denv.login("viewer", "viewer-password-1")
    for method, path in (("post", "/api/v1/pairing/window"), ("post", "/api/v1/displays"), ("get", "/api/v1/pairing/requests")):
        resp = await getattr(denv.client, method)(path, json={"open": True, "name": "x"}, headers=denv.hdr())
        assert resp.status == 403, path


async def test_ws_without_key_or_over_plain_http_is_refused(denv):
    r = await denv.client.get("/api/v1/display/ws")
    assert r.status == 403  # plain HTTP
    r = await denv.client.get("/api/v1/display/ws", headers=HTTPS)
    assert r.status == 401
    r = await denv.client.get("/api/v1/display/ws", headers={**HTTPS, "Authorization": "Bearer ttw_00000000_" + "A" * 43})
    assert r.status == 401 and (await r.json())["error"]["code"] == "key_unknown"


async def test_client_download_is_public_and_matches_checksums(denv):
    from ttywall.web.clientpack import build_installer
    from pathlib import Path

    anon = denv.client
    await anon.post("/api/v1/auth/logout", headers=denv.hdr())
    sums = await (await anon.get("/client/SHA256SUMS")).text()
    sh = await (await anon.get("/client/install.sh")).read()
    tty = await (await anon.get("/client/ttywall-tty")).read()
    assert (await anon.get("/client/nothing")).status == 404
    assert f"{hashlib.sha256(sh).hexdigest()}  ttywall-client-install.sh" in sums
    assert f"{hashlib.sha256(tty).hexdigest()}  ttywall-tty" in sums
    assert sh == build_installer(Path(__file__).resolve().parents[2] / "client")
    assert sh.startswith(b"#!/bin/sh")


async def test_health_reaches_the_api_and_the_displays_page(denv):
    r = await denv.client.post("/api/v1/displays", json={"name": "hall"}, headers=denv.hdr())
    assert r.status in (200, 201)
    from ttywall.transport.displayws import HEALTH_KEYS, _clean_status
    st = _clean_status({"screen": "on", "temp_c": 83.4, "throttled": 0x50005, "cpu_pct": 91.2, "mem_pct": 93.0,
                        "disk_pct": 97.5, "load1": 9.9, "cores": 4, "host_uptime": 7200, "evil": "<b>x</b>"})
    safe = {k: st[k] for k in ("screen", "temp_c", "throttled", *HEALTH_KEYS) if k in st}
    denv.ctx.displays.record_seen("hall", "192.0.2.7", status=safe)
    listing = await (await denv.client.get("/api/v1/displays")).json()
    hall = next(d for d in listing["displays"] if d["name"] == "hall")
    assert hall["health"] == {"cpu_pct": 91.2, "mem_pct": 93.0, "disk_pct": 97.5, "load1": 9.9, "cores": 4,
                              "host_uptime": 7200}
    page = await (await denv.client.get("/displays")).text()
    row = page.split('data-id="hall"', 1)[1]
    cell = row.split('class="health">', 1)[1].split("</td>", 1)[0]
    for text in ("83&deg;C", "</meter> 91%", "</meter> 93%", "</meter> 98%", "load 9.9 of 4 cores", "under-voltage",
                 'class="hv hc"'):
        assert text in cell
    assert "<b>x" not in page


async def test_displays_page_opens_on_add_until_there_is_a_display(tmp_path):
    import dataclasses

    from tests.control.helpers import make_config
    denv = await build_env(data_dir=str(tmp_path / "data"), trusted=("127.0.0.1",),
                           config=dataclasses.replace(make_config(), displays={}))
    await denv.login()
    try:
        await _opens_on_add(denv)
    finally:
        await denv.client.close()
        denv.settings.close()


async def _opens_on_add(denv):
    page = await (await denv.client.get("/displays")).text()
    assert 'id="displays-tabs"' in page and 'data-default="add"' in page
    r = await denv.client.post("/api/v1/displays", json={"name": "desk"}, headers=denv.hdr())
    assert r.status in (200, 201)
    page = await (await denv.client.get("/displays")).text()
    assert 'data-default="add"' not in page and 'data-id="desk"' in page


# ---- client update tracking (#154) -----------------------------------------------------------------------------------

async def _connect(denv, name, hello):
    import json

    r = await denv.client.post("/api/v1/displays", json={"name": name}, headers=denv.hdr())
    key = (await r.json())["api_key"]
    ws = await denv.client.ws_connect("/api/v1/display/ws", headers={**HTTPS, "Authorization": "Bearer " + key})
    await ws.send_bytes(b"J" + json.dumps({"proto": 2, "cols": 80, "rows": 24, "term": "xterm", "hostname": "pi", **hello}).encode())
    for _ in range(50):  # the server keeps the hello once the session is up
        row = next((d for d in denv.ctx.displays.list() if d.name == name), None)
        if row is not None and row.hello:
            break
        await asyncio.sleep(0.05)
    return ws


async def test_hello_tracking_fields_reach_the_api_and_the_page(denv):
    info = denv.ctx.client_pack.info()
    # a client of this build with everything
    gfx = {"w": 1280, "h": 720, "bpp": 32, "fmt": "xrgb8888", "enc": ["idx8z", "xrgb8888z"], "scale": [1], "fps": 20,
           "cell": [8, 16], "layer": 1}
    ws1 = await _connect(denv, "current", {"client": "ttywall-tty/" + info["version"], "sha256": info["sha256"],
                                          "build": info["build"], "caps": ["blank", "keys", "gfx", "vtlock"], "gfx": gfx})
    # a client of another file, an old client without the fields, and a hostile one
    ws2 = await _connect(denv, "stale", {"client": "ttywall-tty/0.1.0", "sha256": "b" * 64, "caps": ["blank", "keys"]})
    ws3 = await _connect(denv, "ancient", {"client": "ttywall-tty/0.0.9", "caps": ["blank"]})
    ws4 = await _connect(denv, "evil", {"client": "x/1", "sha256": "<script>", "build": "<b>x</b>", "caps": ["keys"]})
    try:
        docs = {d["name"]: d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"]}
        assert docs["current"]["client_status"]["status"] == "up_to_date"
        assert docs["current"]["client_status"]["client_build"] == info["build"]
        assert docs["stale"]["client_status"]["status"] == "update_available"
        assert docs["ancient"]["client_status"]["status"] == "unknown" and docs["ancient"]["client_status"]["outdated"]
        assert docs["evil"]["client_status"]["status"] == "unknown" and docs["evil"]["client_status"]["client_sha256"] is None
        page = await (await denv.client.get("/displays", headers=HTTPS)).text()
        assert page.count('data-status="up_to_date"') == 1 and page.count('data-status="update_available"') == 1
        assert page.count('data-status="unknown"') == 2 and "&lt;script&gt;" not in page and "<script>" not in page.split("<tbody>")[1].split("</tbody>")[0]
        assert "sudo sh ttywall-client-install.sh --upgrade" in page and "/client/install.sh" in page
        assert "up to date" in page and "update available" in page and "unknown (old client)" in page
        sha = denv.ctx.client_pack.installer_sha256()
        assert str(markupsafe.escape(f'echo "{sha}  ttywall-client-install.sh" | sha256sum -c')) in page
    finally:
        for w in (ws1, ws2, ws3, ws4):
            await w.close()


async def test_features_missing_follows_the_display_mode(denv):
    """A current client on a console without a framebuffer is "up to date" in text mode and "features missing" (with
    the client's own reason) once the display is switched to graphics."""
    info = denv.ctx.client_pack.info()
    ws = await _connect(denv, "nofb", {"client": "ttywall-tty/" + info["version"], "sha256": info["sha256"],
                                       "build": info["build"], "caps": ["blank", "keys", "vtlock"], "gfx_error": "no /dev/fb0"})
    try:
        async def status():
            docs = {d["name"]: d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"]}
            return docs["nofb"]["id"], docs["nofb"]["client_status"]

        did, st = await status()
        assert st["status"] == "up_to_date" and st["missing"] == []
        r = await denv.client.post(f"/api/v1/displays/{did}/command", json={"command": "mode", "mode": "graphics"},
                                   headers=denv.hdr())
        assert r.status == 200, await r.text()
        _, st = await status()
        assert st["status"] == "features_missing" and st["missing"] == ["gfx"] and "no /dev/fb0" in st["changes"][0]
        page = await (await denv.client.get("/displays", headers=HTTPS)).text()
        assert 'data-status="features_missing"' in page and "an upgrade does not change this" in page
    finally:
        await ws.close()


def test_clock_warn_seconds():
    from types import SimpleNamespace as N
    from ttywall.web.pages import clock_warn_seconds as f
    P = lambda **raw: N(type="displays", raw=raw)  # noqa: E731
    assert f(N(plugins=[])) == 60
    assert f(N(plugins=[P(clock_warn=120)])) == 120
    assert f(N(plugins=[P(clock_warn=0)])) == 3600  # default clock_crit
    assert f(N(plugins=[P(clock_warn=0), P(clock_warn=30)])) == 30
    assert f(N(plugins=[P(enabled=False, clock_warn=5)])) == 60
    assert f(N(plugins=[P(clock_warn=0, clock_crit=600)])) == 600  # warning off: the page flags from critical
    assert f(N(plugins=[P(clock_warn=0, clock_crit=0)])) == 0


async def test_bell_quiet_override_is_shown_and_can_be_dropped(denv):
    """#464: the display document says which quiet-hours parts a command overrides and what is in force; one command drops them."""
    ws = await _connect(denv, "quiet", {"client": "ttywall-tty/0.1.0", "caps": ["blank", "bell"]})
    try:
        async def doc():
            return next(d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"] if d["name"] == "quiet")

        d = await doc()
        did = d["id"]
        assert d["effective"]["bell_quiet"] is None and d["effective"]["bell_quiet_override"] == []
        denv.ctx.controller.set_bell_quiet(did, "from", "22:00")
        denv.ctx.controller.set_bell_quiet(did, "to", "07:00")
        denv.ctx.controller.set_bell_quiet(did, "mode", "once")
        d = await doc()
        assert d["effective"]["bell_quiet"] == {"from": "22:00", "to": "07:00", "mode": "once"}
        assert d["effective"]["bell_quiet_override"] == ["from", "to", "mode"] and d["bell_quiet"] is None
        r = await denv.client.post(f"/api/v1/displays/{did}/command", json={"command": "bell_quiet_clear"}, headers=denv.hdr())
        assert r.status == 200, await r.text()
        d = await doc()
        assert d["effective"]["bell_quiet"] is None and d["effective"]["bell_quiet_override"] == []
    finally:
        await ws.close()


async def test_console_rotation_reaches_the_api_and_the_page(denv):
    """#147: the fbcon rotation of the hello is shown beside the display's size; a bad value counts as not turned."""
    gfx = {"w": 1920, "h": 1080, "bpp": 32, "fmt": "xrgb8888", "enc": ["idx8z", "xrgb8888z"], "scale": [1], "fps": 20,
           "rotate": 1}
    ws1 = await _connect(denv, "tall", {"cols": 135, "rows": 120, "rotate": 1, "caps": ["blank", "gfx"], "gfx": gfx})
    ws2 = await _connect(denv, "flat", {"rotate": "<b>9</b>"})
    try:
        docs = {d["name"]: d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"]}
        assert docs["tall"]["console_rotate"] == 1 and docs["tall"]["graphics"]["rotate"] == 1
        assert docs["flat"]["console_rotate"] == 0 and docs["flat"]["graphics"]["rotate"] == 0
        page = await (await denv.client.get("/displays", headers=HTTPS)).text()
        tall = page.split('data-id="tall"', 1)[1].split("</tr>", 1)[0]
        assert "135x120" in tall and "portrait (turned 90&deg;)" in tall
        flat = page.split('data-id="flat"', 1)[1].split("</tr>", 1)[0]
        assert "turned" not in flat and "<b>9" not in page
    finally:
        for w in (ws1, ws2):
            await w.close()


async def test_screensaver_setting_and_command(denv):
    """#89: the display's screensaver setting is saved through the assignment, listed, and can be set by command."""
    ws = await _connect(denv, "saver", {"client": "ttywall-tty/0.1.0", "caps": ["blank"]})
    try:
        async def doc():
            return next(d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"] if d["name"] == "saver")

        d = await doc()
        did = d["id"]
        assert d["screensaver"]["style"] == "off" and d["effective"]["screensaver"]["reason"] == "off"
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": {"style": "rain", "after": 5}}, headers=denv.hdr())
        assert r.status == 200, await r.text()
        assert denv.ctx.settings.get_object("display_configs", did).doc["screensaver"] == {"style": "rain", "after": 5}
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": {"style": "disco"}}, headers=denv.hdr())
        assert r.status == 422
        # #556: defaults are not stored; an empty interrupt_on is (nothing but "other" ends it); bad values are refused
        sv = {"style": "random", "after": 5, "interrupt_on": ["problem", "message", "key"], "blocked_by": ["acked"], "resume_after": 0,
              "every": 2, "playlist": ["rain"], "allow_heavy": False}
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": sv}, headers=denv.hdr())
        assert r.status == 200, await r.text()
        assert denv.ctx.settings.get_object("display_configs", did).doc["screensaver"] == {
            "style": "random", "after": 5, "blocked_by": ["acked"], "every": 2, "playlist": ["rain"]}
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": {"style": "rain", "interrupt_on": []}}, headers=denv.hdr())
        assert r.status == 200 and denv.ctx.settings.get_object("display_configs", did).doc["screensaver"]["interrupt_on"] == []
        for bad in ({"interrupt_on": ["bell"]}, {"blocked_by": ["info"]}, {"playlist": ["disco"]}, {"every": -1}, {"interrupt_on": "key"}):
            r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": {"style": "rain", **bad}}, headers=denv.hdr())
            assert r.status == 422, bad
        r = await denv.client.post(f"/api/v1/displays/{did}/command", json={"command": "screensaver", "screensaver": "starfield"}, headers=denv.hdr())
        assert r.status == 200, await r.text()
        assert denv.ctx.store.display_state(did)["screensaver"] == "starfield"
        r = await denv.client.post(f"/api/v1/displays/{did}/command", json={"command": "screensaver", "screensaver": "disco"}, headers=denv.hdr())
        assert r.status == 400
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"screensaver": None}, headers=denv.hdr())
        assert "screensaver" not in denv.ctx.settings.get_object("display_configs", did).doc
    finally:
        await ws.close()


async def test_header_override_assignment(denv):
    """#11: the display's header clock override is saved through the assignment, listed, refused when bad, removed when empty."""
    ws = await _connect(denv, "hdr", {"client": "ttywall-tty/0.1.0", "caps": ["blank"]})
    try:
        async def doc():
            return next(d for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"] if d["name"] == "hdr")

        did = (await doc())["id"]
        assert (await doc())["header"] == {}
        r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"header": {"clock": "left", "seconds": False, "date": None}},
                                  headers=denv.hdr())
        assert r.status == 200, await r.text()
        assert (await r.json())["header"] == {"clock": "left", "seconds": False}
        assert denv.ctx.settings.get_object("display_configs", did).doc["header"] == {"clock": "left", "seconds": False}
        for bad in ({"clock": "middle"}, {"date": "yes"}, {"colour": True}, ["left"], "left"):
            r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"header": bad}, headers=denv.hdr())
            assert r.status == 422, bad
        assert denv.ctx.settings.get_object("display_configs", did).doc["header"] == {"clock": "left", "seconds": False}
        for empty in ({}, {"clock": ""}, None):
            r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"header": {"clock": "off"}}, headers=denv.hdr())
            assert r.status == 200
            r = await denv.client.put(f"/api/v1/displays/{did}/assignment", json={"header": empty}, headers=denv.hdr())
            assert r.status == 200, await r.text()
            assert "header" not in denv.ctx.settings.get_object("display_configs", did).doc
    finally:
        await ws.close()


# ---- reports with keys missing (#752) --------------------------------------------------------------------------------

NET = {"link": "eth0 1000 Mb/s", "clock": True, "gateway": True, "dns": False, "clock_source": "192.0.2.1",
       "clock_synced_ago": 90}
STATUS = {"screen": "on", "temp_c": 50.0, "throttled": 0, "cpu_pct": 10.0, "mem_pct": 20.0, "disk_pct": 30.0,
          "load1": 0.5, "cores": 4, "host_uptime": 7200, "health": {"ip": "192.0.2.7"}, "clock_skew": 0.1, "net": NET}
HELLO = {"client": "ttywall-tty 1.0.0", "hostname": "pi", "cols": 80, "rows": 24, "sha256": "0" * 64,
         "build": "1.0.0+000000000000", "caps": ["keys"], "rotate": 1, "font": "Uni2-Terminus16"}


def _without(doc, key):
    return {k: v for k, v in doc.items() if k != key}


async def _connected(denv, name="desk-1"):   # a display of the test configuration: only those count as connected
    r = await denv.client.post("/api/v1/displays", json={"name": name}, headers=denv.hdr())
    assert r.status in (200, 201)
    denv.registry.add(name, cols=80, rows=24)


async def test_displays_page_renders_with_any_report_key_missing(denv):
    await _connected(denv)
    cases = [("empty", {}, {}), ("empty net", HELLO, {**STATUS, "net": {}})]
    cases += [(f"net.{k}", HELLO, {**STATUS, "net": _without(NET, k)}) for k in NET]
    cases += [(f"net.{k} only", HELLO, {**STATUS, "net": {k: NET[k]}}) for k in NET]
    cases += [(f"status.{k}", HELLO, _without(STATUS, k)) for k in STATUS]
    cases += [(f"hello.{k}", _without(HELLO, k), STATUS) for k in HELLO if k not in ("cols", "rows")]
    cases += [("hello.size", _without(_without(HELLO, "cols"), "rows"), STATUS)]
    for name, hello, status in cases:
        denv.ctx.displays.record_seen("desk-1", "192.0.2.7", hello=hello, status=status)
        r = await denv.client.get("/displays")
        assert r.status == 200, name
        assert ('class="sub net"' in await r.text()) == bool(status.get("net")), name


async def test_displays_page_net_line_without_a_link(denv):
    await _connected(denv)
    denv.ctx.displays.record_seen("desk-1", "192.0.2.7", status={"net": {"gateway": True, "dns": False}})
    page = await (await denv.client.get("/displays")).text()
    line = page.split('class="sub net"', 1)[1].split(">", 1)[1].split("\n", 1)[0]
    assert line.startswith('<span class="nw">gateway ok</span> &middot; <span class="nw warn-text">dns FAILED')


async def test_one_display_says_what_control_needs(denv):
    """#759: ``control`` of one display: values set by command, what can be chosen; the list does not carry it."""
    r = await denv.client.post("/api/v1/displays", json={"name": "ctl"}, headers=denv.hdr())
    did = (await r.json())["display"]["id"]
    doc = await (await denv.client.get(f"/api/v1/displays/{did}")).json()
    ctl = doc["control"]
    assert ctl["commanded"] == {} and ctl["camera"] is None and ctl["cameras"] == []
    assert "off" in ctl["screensavers"] and "amber" in ctl["themes"] and isinstance(ctl["pages"], list)
    r = await denv.client.post(f"/api/v1/displays/{did}/command", json={"command": "theme", "theme": "amber"}, headers=denv.hdr())
    assert r.status == 200
    ctl = (await (await denv.client.get(f"/api/v1/displays/{did}")).json())["control"]
    assert ctl["commanded"] == {"theme": "amber"}
    listed = (await (await denv.client.get("/api/v1/displays")).json())["displays"]
    assert all("control" not in d for d in listed)


async def test_console_rotate_command(denv):
    """#543: only the four values; a client without ``rotate`` is "not supported by this device"."""
    ws = await _connect(denv, "turns", {"caps": ["blank"]})
    asked: list = []
    try:
        did = next(d["id"] for d in (await (await denv.client.get("/api/v1/displays")).json())["displays"] if d["name"] == "turns")

        def turn(display, turns, *, audit=True):
            asked.append((display, turns))
            return "not_supported" if turns == 1 else "requested"

        denv.ctx.controller.console_rotate = turn

        async def command(value):
            return await denv.client.post(f"/api/v1/displays/{did}/command",
                                          json={"command": "console_rotate", "console_rotate": value}, headers=denv.hdr())

        for bad in (4, -1, True, "1", None):
            assert (await command(bad)).status == 400, bad
        assert asked == []
        r = await command(1)
        assert r.status == 409 and (await r.json())["error"]["message"] == "not supported by this device"
        assert (await command(3)).status == 200 and asked == [(did, 1), (did, 3)]
    finally:
        await ws.close()
