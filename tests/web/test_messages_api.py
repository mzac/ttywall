"""``/api/v1/messages`` and the Messages page (#130): roles and token scopes, validation, audit, rate limit."""
from __future__ import annotations

import pytest

from tests.control.helpers import make_config
from tests.web.conftest import PRESET, build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core import messages as M


@pytest.fixture
async def menv():
    cfg = build_config({"pages": {"p": {"boxes": []}}, "dashboards": {"ops": {"pages": ["p"]}},
                        "displays": {"wall": {}, "desk": {}}})
    e = await build_env(config=cfg)
    await e.login()
    yield e
    await e.client.close()
    e.settings.close()


def audits(e):
    return [(r["actor"], r["action"], r["target"]) for r in e.settings.db.query("SELECT actor, action, target FROM audit")]


async def test_post_list_delete_and_audit(menv):
    st, d = await call(menv, "post", "messages", {"text": "Dinner's ready", "title": "Kitchen", "severity": "warn",
                                                  "ttl": 600, "target": {"display": "wall"}})
    assert st == 201 and d["target"] == {"kind": "display", "name": "wall"} and d["by"] == "admin" and d["origin"] == "web"
    st, lst = await call(menv, "get", "messages")
    assert st == 200 and [m["id"] for m in lst["messages"]] == [d["id"]] and lst["limits"]["max_text"] == M.MAX_TEXT
    st, _ = await call(menv, "delete", f"messages/{d['id']}")
    assert st == 200
    assert (await call(menv, "delete", f"messages/{d['id']}"))[0] == 404
    acts = [a for a in audits(menv) if a[1].startswith("message_")]
    assert [a[1] for a in acts] == ["message_post", "message_delete"] and acts[0][0] == "admin"


@pytest.mark.parametrize("body,code", [({}, "invalid"), ({"text": "a", "severity": "loud"}, "invalid"),
                                       ({"text": "a", "ttl": 0}, "invalid"), ({"text": "a", "color": "red"}, "invalid"),
                                       ({"text": "a", "target": "dashboard:nope"}, "invalid")])
async def test_bad_posts_are_422(menv, body, code):
    st, d = await call(menv, "post", "messages", body)
    assert st == 422 and d["error"]["code"] == code


async def test_viewer_account_has_control_like_everywhere_else(menv):
    """INTERFACES 12: a viewer account is read+control (it may ack and change pages), so it may post and delete."""
    menv.add_user("eve", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer
    c2 = TestClient(TestServer(menv.app))
    await c2.start_server()
    try:
        d = await menv.login("eve", "viewer-password-1", client=c2)
        h = {"X-CSRF-Token": d["csrf_token"]}
        assert (await c2.get("/api/v1/messages")).status == 200
        r = await c2.post("/api/v1/messages", json={"text": "hi"}, headers=h)
        assert r.status == 201 and (await r.json())["by"] == "eve"
        assert (await c2.get("/messages")).status == 200
    finally:
        await c2.close()


async def test_token_scopes(menv):
    ro, ctl = menv.add_token("read", "ro"), menv.add_token("control", "ctl")
    async def req(tok, method, path, **kw):
        return await getattr(menv.client, method)("/api/v1/" + path, headers={"Authorization": f"Bearer {tok}"}, **kw)
    # a fresh client without the session cookie
    menv.client.session.cookie_jar.clear()
    assert (await req(ro, "get", "messages")).status == 200
    assert (await req(ro, "post", "messages", json={"text": "x"})).status == 403
    r = await req(ctl, "post", "messages", json={"text": "from a token"})
    assert r.status == 201 and (await r.json())["origin"] == "api" and (await r.json())["by"] == "token:ctl"
    assert (await req("bad", "get", "messages")).status == 401


async def test_rate_limit_is_429_with_retry_after(menv):
    for _ in range(M.RATE_COUNT):
        assert (await call(menv, "post", "messages", {"text": "n"}))[0] == 201
    r = await menv.client.post("/api/v1/messages", json={"text": "n"}, headers=menv.hdr())
    assert r.status == 429 and r.headers["Retry-After"] and (await r.json())["error"]["code"] == "rate_limited"


async def test_clear_all_and_the_page(menv):
    for i in range(3):
        await call(menv, "post", "messages", {"text": f"m{i}"})
    st, d = await call(menv, "delete", "messages")
    assert st == 200 and d["deleted"] == 3
    r = await menv.client.get("/messages")
    html = await r.text()
    assert r.status == 200 and "msg-form" in html and "wall" in html


async def test_text_is_stored_clean(menv):
    st, d = await call(menv, "post", "messages", {"text": "a\x1b[2Jb\nc"})
    assert st == 201 and "\x1b" not in d["text"] and "\n" not in d["text"]
