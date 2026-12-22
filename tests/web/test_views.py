"""M7 acceptance: secrets in no answer, untrusted text, problems control, live events, web shell."""

from __future__ import annotations

import asyncio
import re

import yaml

from tests.render.test_layout import info
from tests.web.conftest import PRESET, build_env
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX
from ttywall.web.help import DOCS as HELP_DOCS

XSS = "<script>alert(1)</script>"
ESC = "boom \x1b[2J\x1b]0;pwned\x07 end"
SECRET = "S3cr3t-value-for-the-walk"
ENV_SECRET = "mqtt-env-password-value"


async def test_no_secret_in_any_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("WALK_MQ_PW", ENV_SECRET)
    pwfile = tmp_path / "pw"
    pwfile.write_text("mqtt-file-password-value")
    e = await build_env(data_dir=str(tmp_path / "d"))
    try:
        st = e.settings
        st.import_document(yaml.safe_load(f"""
plugins:
  - id: clk
    type: clock
mqtt:
  host: 192.0.2.10
  instance: ttywall
  username: someuser
  password_env: WALK_MQ_PW
  password_file: {pwfile}
"""), actor="test")
        st.set_secret("plugins", "clk", "token", SECRET, actor="test")
        st.set_secret("settings", "mqtt", "password", SECRET + "-mqtt", actor="test")
        await e.login()
        e.store.publish("a", Snapshot(items=[Item("x", "disk", Severity.WARN, "detail")]))
        forbidden = [SECRET, ENV_SECRET, "mqtt-file-password-value", str(pwfile), "scrypt$", PRESET,
                     "AAAAC3NzaC1lZDI1NTE5", "WALK_MQ_PW"]
        # the master key (as stored in the generated key file) must not show either
        keyfile = tmp_path / "d" / "secret.key"
        assert keyfile.exists()
        forbidden.append(keyfile.read_text().strip())
        walked = 0
        for r in list(e.app.router.routes()):
            info_ = r.resource.get_info()
            path = info_.get("path") or info_.get("formatter") or ""
            if r.method != "GET" or path.startswith("/static") or path.endswith("/events") or "{" in path.replace("{id}", "").replace("{section}", ""):
                continue
            path = path.replace("{id}", "clk").replace("{section}", "mqtt")
            resp = await e.client.get(path)
            body = await resp.text()
            assert resp.status in (200, 404) or (path == "/api/v1/view" and resp.status == 400) or (path == "/api/v1/auth/oidc/reauth" and resp.status == 422) or (path in ("/api/v1/display/ws", "/api/v1/system/backups/latest") and resp.status in (401, 403)), (path, resp.status)
            for f in forbidden:
                assert f not in body, (path, f)
            walked += 1
        for sec in ("general", "mqtt", "problems", "rules"):
            body = await (await e.client.get(f"/api/v1/settings/{sec}")).text()
            for f in forbidden:
                assert f not in body, (sec, f)
        assert walked >= 18
        # what is shown for the secret is only that it is set
        src = await (await e.client.get("/api/v1/plugins/clk")).json()
        assert src["secrets"] == [{"name": "token", "set": True, "updated": src["secrets"][0]["updated"],
                                   "needs_reentry": False}]
        mq = await (await e.client.get("/api/v1/settings/mqtt")).json()
        assert mq["settings"]["password_env"] == "(from environment)"
        assert mq["settings"]["password_file"] == "(from file)"
        # SSE stream too
        async with e.client.get("/api/v1/events") as r:
            chunk = await asyncio.wait_for(r.content.readuntil(b"\n\n"), 5)
            assert b"event: state" in chunk
            for f in forbidden:
                assert f.encode() not in chunk
    finally:
        await e.client.close()
        e.settings.close()


async def test_untrusted_text_in_browser_and_on_display(env):
    env.store.publish("a", Snapshot(items=[Item("x1", XSS, Severity.CRIT, "<img src=x onerror=alert(2)>"),
                                           Item("x2", ESC, Severity.WARN, "d\x1b[31m")]))
    for path in ("/", "/problems"):
        html = await (await env.client.get(path)).text()
        if path == "/problems":
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
            assert "&lt;img src=x onerror=alert(2)&gt;" in html
            assert "boom \u241b[2J\u241b]0;pwned\u2407 end" in html  # shown literally, ESC made visible
        assert "<script>alert" not in html and "<img src=x" not in html
        assert "\x1b" not in html and "\x07" not in html
    # the API keeps the data (JSON-escaped); it never needs HTML escaping, the client side uses textContent
    js = await (await env.client.get("/static/app.js")).text()
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    d = await (await env.client.get("/api/v1/problems")).json()
    assert any(p["title"] == XSS for p in d["problems"])

    # on a display: only printable code points reach the cell grid
    env.store.pages = {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}
    g = render_page(env.store, "main", 120, 33, LINUX, 0, info(now=env.store.clock()))
    cps = set(g.cp)
    assert not [c for c in cps if c < 0x20 or 0x7F <= c < 0xA0]
    text = "\n".join(g.text_lines())
    assert "[2J" in text and "script" in text  # shown literally, not interpreted


async def test_ack_one_all_mute_unmute(env):
    env.store.publish("a", Snapshot(items=[Item("x", "one", Severity.CRIT), Item("y", "two", Severity.WARN)]))
    c = env.client
    d = await (await c.get("/api/v1/problems")).json()
    assert d["counts"]["unacked"] == 2
    r = await c.post("/api/v1/problems/ack", json={"keys": ["a|x", "nope"]}, headers=env.hdr())
    assert await r.json() == {"acked": 1, "unknown": ["nope"]}
    assert env.store.counts()["unacked"] == 1
    r = await c.post("/api/v1/problems/ack", json={"all": True}, headers=env.hdr())
    assert (await r.json())["acked"] == 1 and env.store.counts()["unacked"] == 0
    assert (await c.post("/api/v1/problems/ack", json={}, headers=env.hdr())).status == 400
    assert (await c.post("/api/v1/problems/ack", json={"keys": "a|x"}, headers=env.hdr())).status == 400

    r = await c.post("/api/v1/mute", json={"minutes": 10}, headers=env.hdr())
    until = (await r.json())["muted_until"]
    assert abs(until - (env.store.clock() + 600)) < 1 and env.store.muted_until == until
    for bad in ({"minutes": 0}, {"minutes": -5}, {"minutes": "x"}, {"minutes": True}, {"minutes": 10 ** 9}):
        assert (await c.post("/api/v1/mute", json=bad, headers=env.hdr())).status == 400
    r = await c.post("/api/v1/mute", json={}, headers=env.hdr())  # default duration
    assert r.status == 200
    r = await c.delete("/api/v1/mute", headers=env.hdr())
    assert (await r.json())["muted_until"] is None and env.store.muted_until is None


async def test_state_shape_and_events_stream(env):
    d = await (await env.client.get("/api/v1/state")).json()
    assert {"version", "now", "counts", "sources", "problems", "displays", "muted_until"} <= set(d)
    assert await (await env.client.get("/api/state")).json() == d  # the alias
    async with env.client.get("/api/v1/events") as r:
        assert r.headers["Content-Type"].startswith("text/event-stream")
        first = await asyncio.wait_for(r.content.readuntil(b"\n\n"), 5)
        assert first.startswith(b"event: state\ndata: ")
        env.store.publish("zzz", Snapshot(items=[Item("k", "pushed", Severity.CRIT)]))
        second = await asyncio.wait_for(r.content.readuntil(b"\n\n"), 5)
        assert b"pushed" in second


async def test_events_need_sign_in(env):
    env.client.session.cookie_jar.clear()
    assert (await env.client.get("/api/v1/events")).status == 401


async def test_shell_is_prefix_safe_and_has_logo(env):
    env.client.session.cookie_jar.clear()
    for path in ("/login", "/static/app.css", "/static/app.js", "/static/logo.svg"):
        assert (await env.client.get(path)).status == 200
    svg = await (await env.client.get("/static/logo.svg")).text()
    assert "ttywall logo" in svg
    await env.login()
    for path in ("/", "/problems", "/sources", "/displays", "/pages", "/alerts", "/settings", "/users", "/history",
                 "/about", "/password"):
        html = await (await env.client.get(path)).text()
        # every reference is relative: no href/src starting with a slash or a scheme
        refs = re.findall(r'(?:href|src|action)="([^"]*)"', html)
        assert refs, path
        # the one exception: the help panel's "Full documentation" link to the repository's docs (a link, never fetched)
        assert not [x for x in refs if x.startswith(("/", "http:", "https:", "//")) and not x.startswith(HELP_DOCS)], (path, refs)
        assert "static/logo.svg" in html and "static/app.js" in html and "static/app.css" in html
    js = await (await env.client.get("/static/app.js")).text()
    assert not re.search(r"""fetch\(\s*['"]/""", js) and "'api/v1/" in js and "EventSource('api/v1/events')" in js


async def test_read_only_views_show_content(env):
    from ttywall.settings.process import ProcessSettings  # noqa: F401

    env.settings.import_document(yaml.safe_load("plugins:\n  - id: clk\n    type: clock\n"), actor="t")
    html = await (await env.client.get("/sources")).text()
    assert "clk" in html and "clock" in html
    assert "admin" in await (await env.client.get("/users")).text()
    h = await (await env.client.get("/history")).text()
    assert "login" in h and "Configuration revisions" in h
    pt = await (await env.client.get("/api/v1/plugin-types")).json()
    assert any(t["type"] == "clock" for t in pt["types"])
    info_ = await (await env.client.get("/api/v1/system/info")).json()
    from ttywall.plugins.base import API_VERSION
    assert info_["plugin_api"] == "%d.%d" % API_VERSION and info_["version"]
    users = (await (await env.client.get("/api/v1/users")).json())["users"]
    assert users[0]["name"] == "admin" and "password_hash" not in users[0]
    ses = (await (await env.client.get("/api/v1/sessions")).json())["sessions"]
    assert ses[0]["current"] and len(ses[0]["id"]) == 12


async def test_error_shapes(env):
    r = await env.client.get("/api/v1/nope")
    assert r.status == 403 or r.status == 404  # admin default-deny, then not found
    assert (await r.json())["error"]["code"] in ("not_found", "forbidden")
    r = await env.client.put("/api/v1/state", json={}, headers=env.hdr())
    assert r.status == 405 and (await r.json())["error"]["code"] == "method_not_allowed"
    r = await env.client.get("/api/v1/plugins/none")
    assert r.status == 404 and (await r.json())["error"]["code"] == "not_found"
    r = await env.client.get("/api/v1/audit?limit=abc")
    assert r.status == 400


async def test_probes_stay_open_and_unchanged(env):
    env.client.session.cookie_jar.clear()
    for p in ("/livez", "/readyz", "/metrics"):
        r = await env.client.get(p)
        assert r.status == 200
        assert "Content-Security-Policy" not in r.headers


async def test_about_origins_usage_and_log(env):
    import logging

    from ttywall import logtail

    logtail.install()
    logging.getLogger("ttywall.test").warning("calling https://user:hunter2pass@example.com/x?token=abc123 now")
    info_ = await (await env.client.get("/api/v1/system/info")).json()
    assert info_["plugins"]["origins"]["clock"] == "built-in"
    assert "data_usage" in info_
    lines = (await (await env.client.get("/api/v1/system/log")).json())["lines"]
    joined = "\n".join(lines)
    assert "calling https://***@example.com" in joined and "hunter2pass" not in joined and "abc123" not in joined
    assert len(lines) <= 200
    html = await (await env.client.get("/about")).text()
    assert "Origin" in html and "built-in" in html and "log-tail" in html


def test_log_tail_and_origins_unit(tmp_path):
    from ttywall.plugins.base import load_registry
    from ttywall.web.api_config import data_usage

    (tmp_path / "x.py").write_text(
        "from ttywall.plugins.base import Plugin\nclass X(Plugin):\n    name='xx'\n    api=1\n"
        "    async def run(self, ctx):\n        pass\n")
    reg = load_registry([str(tmp_path)])
    assert reg.origins["clock"] == "built-in" and reg.origins["xx"].startswith("plugin directory")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_bytes(b"x" * 1000)
    du = data_usage(str(tmp_path))
    assert du["parts"]["d"] == 1000 and du["total"] >= 1000


async def test_status_warns_on_plaintext_displays(env):
    import dataclasses

    from ttywall.web.pages import warnings

    assert not any("Plaintext" in w for w in warnings(env.ctx))
    cfg = dataclasses.replace(env.ctx.config_getter(), allow_plaintext_displays=True)
    env.ctx.config_getter = lambda: cfg
    assert any("Plaintext displays are allowed" in w for w in warnings(env.ctx))
    assert "Plaintext displays are allowed" in await (await env.client.get("/")).text()
    # the top bar's chip (#755) counts the warnings on every page, for administrators only
    n = len(warnings(env.ctx))
    for path in ("/", "/problems"):
        page = await (await env.client.get(path)).text()
        assert 'class="syswarn"' in page and f'title="{n} warning' in page
    env.add_user("vera", "viewer", "viewer-password-1")
    await env.login("vera", "viewer-password-1")
    page = await (await env.client.get("/problems")).text()
    assert 'class="mainnav"' in page and "syswarn" not in page and 'href="settings"' not in page
