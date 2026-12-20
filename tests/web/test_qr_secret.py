"""The write-only Wi-Fi password of a ``qr`` box (#228): stored encrypted per page, never returned, tied to its page."""

from __future__ import annotations

import pytest

from ttywall.render import qrwidget as QW

PW = "wifi-pass-value-4242"
NAME = "qr_abcd1234"
BOX = {"widget": "qr", "at": [0, 0, 6, 6], "options": {"type": "wifi", "ssid": "guest", "password_secret": NAME}}


@pytest.fixture(autouse=True)
def lookup(env):
    QW.set_secret_lookup(env.settings.page_secret)
    yield
    QW.set_secret_lookup(None)


async def call(env, method, path, body=None):
    r = await getattr(env.client, method)("/api/v1/" + path, json=body, headers=env.hdr())
    return r.status, await r.json()


async def page_with_box(env, pid="wifi"):
    st, _ = await call(env, "put", f"pages/{pid}", {"boxes": [{"widget": "qr", "at": [0, 0, 6, 6],
                                                              "options": {"type": "wifi", "ssid": "guest"}}]})
    assert st == 201, _
    return pid


async def test_set_use_never_returned_and_removed_with_the_box(env):
    pid = await page_with_box(env)
    st, d = await call(env, "put", f"pages/{pid}/secrets/{NAME}", {"value": PW})
    assert st == 200 and PW not in str(d)
    st, d = await call(env, "put", f"pages/{pid}", {"boxes": [BOX]})
    assert st == 200
    assert QW.payload(BOX["options"])[0] == f"WIFI:T:WPA;S:guest;P:{PW};;"
    seen = []
    for path in ("pages", f"pages/{pid}", "config/history", "audit", "config/export"):
        r = await env.client.get("/api/v1/" + path)
        seen.append(await r.text())
    blob = "\n".join(seen + [str(tuple(r)) for r in env.settings.db.query("SELECT * FROM audit")]
                     + [h["snapshot"] for h in env.settings.db.query("SELECT snapshot FROM history")])
    assert PW not in blob and NAME in blob
    # the box goes: the password goes with it
    st, _ = await call(env, "put", f"pages/{pid}", {"boxes": [{"widget": "note", "at": [0, 0, 4, 2], "options": {"text": "x"}}]})
    assert st == 200 and env.settings.secret_names("pages", pid) == []


async def test_a_page_cannot_name_another_pages_password(env):
    pid = await page_with_box(env)
    await call(env, "put", f"pages/{pid}/secrets/{NAME}", {"value": PW})
    await call(env, "put", f"pages/{pid}", {"boxes": [BOX]})
    st, d = await call(env, "put", "pages/other", {"boxes": [BOX]})
    assert st == 422 and "enter the password again" in d["error"]["message"]
    st, d = await call(env, "post", "pages/preview", {"page": {"boxes": [BOX]}})
    assert st == 422
    st, d = await call(env, "post", "pages/preview", {"page": {"boxes": [BOX]}, "page_id": pid})
    assert st == 200


async def test_name_page_and_value_are_checked_and_rename_keeps_the_value(env):
    pid = await page_with_box(env)
    assert (await call(env, "put", f"pages/{pid}/secrets/not-a-name", {"value": PW}))[0] == 404
    assert (await call(env, "put", f"pages/nope/secrets/{NAME}", {"value": PW}))[0] == 200  # pending (#415)
    assert env.settings.secret_names("pages", "nope") == []
    assert (await call(env, "put", f"pages/{pid}/secrets/{NAME}", {"value": ""}))[0] == 422
    await call(env, "put", f"pages/{pid}/secrets/{NAME}", {"value": PW})
    await call(env, "put", f"pages/{pid}", {"boxes": [BOX]})
    st, _ = await call(env, "post", f"pages/{pid}/rename", {"to": "wifi2"})
    assert st == 200 and env.settings.get_secret("pages", "wifi2", NAME) == PW
    assert env.settings.secret_names("pages", pid) == []
    st, _ = await call(env, "delete", f"pages/wifi2/secrets/{NAME}")
    assert st == 200 and QW.password_of(BOX["options"]) is None


async def test_viewer_cannot_write_it(env):
    pid = await page_with_box(env)
    r = await env.client.put(f"/api/v1/pages/{pid}/secrets/{NAME}", json={"value": PW})
    assert r.status in (401, 403)


# --- a page that is not saved yet (#415) ---

async def test_pending_password_moves_under_the_page_on_first_save(env):
    st, d = await call(env, "put", f"pages/guest/secrets/{NAME}", {"value": PW})
    assert st == 200 and d == {"stored": True, "pending": True} and PW not in str(d)
    assert env.settings.get_object("pages", "guest") is None and env.settings.secret_names("pages", "guest") == []
    big = {**BOX, "at": [0, 0, 12, 12]}
    st, d = await call(env, "post", "pages/preview", {"page": {"boxes": [big]}, "page_id": "guest"})
    assert st == 200 and PW not in str(d)
    st, d = await call(env, "post", "pages/preview", {"page": {"boxes": [BOX]}, "page_id": "other"})
    assert st == 422
    st, d = await call(env, "put", "pages/other", {"boxes": [BOX]})  # tied to the page id
    assert st == 422 and "enter the password again" in d["error"]["message"]
    st, d = await call(env, "put", "pages/guest", {"boxes": [BOX]})
    assert st == 201 and PW not in str(d)
    assert env.settings.get_secret("pages", "guest", NAME) == PW
    blob = "\n".join([await (await env.client.get("/api/v1/" + p)).text()
                      for p in ("pages", "pages/guest", "config/history", "audit", "config/export")]
                     + [str(tuple(r)) for r in env.settings.db.query("SELECT * FROM audit")]
                     + [h["snapshot"] for h in env.settings.db.query("SELECT snapshot FROM history")])
    assert PW not in blob
    st, _ = await call(env, "put", "pages/guest", {"boxes": [BOX]})  # nothing pending any more
    assert st == 200


async def test_pending_password_never_saved_expires_or_is_deleted(env):
    from ttywall.web.pending import PENDING
    await call(env, "put", f"pages/draft/secrets/{NAME}", {"value": PW})
    pend = env.client.app[PENDING]
    owner = next(k[0] for k in pend._items)
    assert pend.names(owner, "draft") == [NAME]
    st, _ = await call(env, "delete", f"pages/draft/secrets/{NAME}")
    assert st == 200 and pend.names(owner, "draft") == []
    await call(env, "put", f"pages/draft/secrets/{NAME}", {"value": PW})
    # a save without a box naming it drops the pending value and stores nothing
    st, _ = await call(env, "put", "pages/draft", {"boxes": [{"widget": "note", "at": [0, 0, 4, 2], "options": {"text": "x"}}]})
    assert st == 201 and env.settings.secret_names("pages", "draft") == [] and pend.names(owner, "draft") == []
    # expiry
    await call(env, "put", f"pages/later/secrets/{NAME}", {"value": PW})
    for k, (v, _) in list(pend._items.items()):
        pend._items[k] = (v, 0.0)
    assert pend.names(owner, "later") == [] and not pend._items


async def test_pending_is_per_session_and_bounded(env):
    from ttywall.web.pending import MAX_PER_OWNER, PendingSecrets
    p = PendingSecrets()
    assert p.put("a", "pg", NAME, PW) and p.names("b", "pg") == []
    for i in range(MAX_PER_OWNER):
        p.put("c", "pg", f"qr_aaaa{i:04d}", "x")
    assert not p.put("c", "pg", "qr_zzzzzzzz", "x")
    assert p.take("a", "pg", set()) == {} and p.names("a", "pg") == []


async def test_pending_name_checks_and_existing_bootstrap_page(env):
    assert (await call(env, "put", f"pages/draft/secrets/not-a-name", {"value": PW}))[0] == 404
    assert (await call(env, "put", f"pages/bad%20id!/secrets/{NAME}", {"value": PW}))[0] in (404, 405)


async def test_pending_goes_with_the_session_on_logout(env):
    from ttywall.web.pending import PENDING
    pend = env.client.app[PENDING]
    st, d = await call(env, "put", f"pages/draft/secrets/{NAME}", {"value": PW})
    assert st == 200 and d.get("pending") and pend._items
    r = await env.client.post("/api/v1/auth/logout", headers=env.hdr())
    assert r.status == 200
    assert not pend._items


async def test_pending_password_follows_a_rename_before_the_first_save(env):
    """#462: guest -> guest-wifi before the first save."""
    st, _ = await call(env, "put", f"pages/guest/secrets/{NAME}", {"value": PW})
    assert st == 200
    st, d = await call(env, "post", "pages/guest/pending-secrets/move", {"to": "guest-wifi"})
    assert st == 200 and d == {"moved": 1} and PW not in str(d)
    st, _ = await call(env, "put", "pages/guest-wifi", {"boxes": [BOX]})
    assert st == 201 and env.settings.get_secret("pages", "guest-wifi", NAME) == PW
    assert (await call(env, "post", "pages/guest/pending-secrets/move", {"to": "x y"}))[0] == 422
    st, _ = await call(env, "post", "pages/other/pending-secrets/move", {"to": "guest-wifi"})
    assert st == 409  # a stored page is not a target


async def test_preview_draws_the_pending_password_and_never_returns_it(env):
    await call(env, "put", f"pages/guest/secrets/{NAME}", {"value": PW})
    big = {**BOX, "at": [0, 0, 12, 12]}
    st, d = await call(env, "post", "pages/preview", {"page": {"boxes": [big]}, "page_id": "guest"})
    assert st == 200 and PW not in str(d) and "entered again" not in str(d)
    text = "".join(str(r) for r in d["lines"])
    assert "qr:" not in text and ("\u2580" in text or "\u2588" in text)
    # another page id of the same session sees nothing of it
    st, _ = await call(env, "post", "pages/preview", {"page": {"boxes": [BOX]}, "page_id": "elsewhere"})
    assert st == 422
