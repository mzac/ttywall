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


async def test_browser_view_of_a_dashboard_shows_its_banner(menv):
    """``/view?dashboard=`` (the read-only browser view) shows what every display of the dashboard gets: messages for
    all displays and for the dashboard, not one display's own."""
    st, before = await call(menv, "get", "view?dashboard=ops&cols=80&rows=24")
    assert st == 200
    await call(menv, "post", "messages", {"text": "Change window tonight", "target": {"dashboard": "ops"}})
    await call(menv, "post", "messages", {"text": "Only for the wall", "target": {"display": "wall"}})
    st, d = await call(menv, "get", "view?dashboard=ops&cols=80&rows=24")
    assert st == 200
    assert "Change window tonight" in str(d["lines"]) and "Only for the wall" not in str(d["lines"])
    assert "Change window tonight" not in str(before["lines"])


async def test_editor_preview_of_the_messages_box_lists_the_messages(menv):
    await call(menv, "post", "messages", {"text": "Shown in the preview", "target": {"display": "desk"}})
    st, d = await call(menv, "post", "pages/preview", {"page": {"grid": {"cols": 1, "rows": 1}, "boxes": [{"widget": "messages", "at": [0, 0, 1, 1]}]}, "cols": 80, "rows": 24})
    assert st == 200, d
    assert "Shown in the preview" in str(d["lines"])


async def test_note_box_in_widgets_preview_and_page_write(menv):
    """The core ``note`` widget (#131): offered by /widgets, previewed, and its options checked on a page write."""
    st, d = await call(menv, "get", "widgets")
    assert st == 200 and any(w["widget"] == "note" and w["source"] is None for w in d["widgets"])
    page = {"grid": {"cols": 1, "rows": 1},
            "boxes": [{"widget": "note", "at": [0, 0, 1, 1], "options": {"text": "Guest net: example-net"}}]}
    st, d = await call(menv, "post", "pages/preview", {"page": page, "cols": 80, "rows": 24})
    assert st == 200, d
    assert "Guest net: example-net" in str(d["lines"])
    bad = {**page, "boxes": [{"widget": "note", "at": [0, 0, 1, 1], "options": {"text": "x", "align": "up"}}]}
    st, d = await call(menv, "put", "pages/notes", bad)
    assert st == 422 and "align" in str(d)
    st, d = await call(menv, "put", "pages/notes", page)
    assert st in (200, 201), d


async def test_qr_box_widget_and_password_references(menv):
    """The core ``qr`` widget (#132): offered, previewed; ``password_file``/``password_env`` cannot be added through
    the web interface (a preview would read the file onto the screen)."""
    st, d = await call(menv, "get", "widgets")
    assert st == 200 and any(w["widget"] == "qr" and w["source"] is None for w in d["widgets"])
    page = {"grid": {"cols": 1, "rows": 1},
            "boxes": [{"widget": "qr", "at": [0, 0, 1, 1], "options": {"type": "url", "url": "https://example.com/"}}]}
    st, d = await call(menv, "post", "pages/preview", {"page": page, "cols": 120, "rows": 40})
    assert st == 200, d
    assert "\u2588" in str(d["lines"]) or "\u2580" in str(d["lines"])  # modules, not a notice
    ref = {**page, "boxes": [{"widget": "qr", "at": [0, 0, 1, 1],
                              "options": {"ssid": "n", "password_file": "/etc/hostname"}}]}
    for path, verb in (("pages/preview", "post"), ("pages/qrp", "put")):
        body = {"page": ref, "cols": 120, "rows": 40} if verb == "post" else ref
        st, d = await call(menv, verb, path, body)
        assert st == 422 and "configuration file" in str(d), (path, d)
    st, d = await call(menv, "put", "pages/qrp", page)
    assert st in (200, 201), d
