"""``/api/v1/pictures`` (#283): admin upload and delete, size and type limits, names only in every answer."""
from __future__ import annotations

import io

import aiohttp
import pytest
from PIL import Image

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.core.pictures import PICTURE_SOURCE, PictureStore


class Hub:
    def __init__(self):
        self.forgotten = []

    def forget(self, source, camera):
        self.forgotten.append((source, camera))

    def peek(self, source, camera):
        return None


@pytest.fixture
async def penv():
    e = await build_env()
    await e.login()
    e.store.pictures = PictureStore(e.settings.db)
    e.registry.cameras = Hub()
    e.registry.poke = lambda: None
    yield e
    await e.client.close()
    e.settings.close()


def png(size=(40, 20)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (1, 2, 3)).save(out, "PNG")
    return out.getvalue()


def form(name, data):
    f = aiohttp.FormData()
    f.add_field("name", name)
    f.add_field("file", data, filename="../../x.png", content_type="image/png")
    return f


async def upload(e, name, data, **kw):
    r = await e.client.post("/api/v1/pictures", data=form(name, data), headers=kw.get("headers", e.hdr()))
    return r.status, await r.json()


async def test_upload_list_replace_delete(penv):
    st, d = await upload(penv, "Floor plan", png())
    assert st == 201 and d["camera"] == f"{PICTURE_SOURCE}/Floor plan" and (d["width"], d["height"]) == (40, 20)
    st, d = await upload(penv, "Floor plan", png((20, 10)))
    assert st == 200 and d["width"] == 20
    assert penv.registry.cameras.forgotten == [(PICTURE_SOURCE, "Floor plan")] * 2
    st, d = await call(penv, "get", "pictures")
    assert [p["name"] for p in d["pictures"]] == ["Floor plan"] and "data" not in d["pictures"][0]
    st, d = await call(penv, "get", "cameras")
    assert [(c["source"], c["camera"], c["kind"]) for c in d["cameras"]] == [(PICTURE_SOURCE, "Floor plan", "picture")]
    for path in ("pictures/Floor%20plan", "pictures/Floor%20plan/image"):      # no endpoint returns a picture
        assert (await penv.client.get(f"/api/v1/{path}", headers=penv.hdr())).status in (404, 405)
    st, _ = await call(penv, "delete", "pictures/Floor%20plan")
    assert st == 200 and penv.store.pictures.list() == []
    st, _ = await call(penv, "delete", "pictures/Floor%20plan")
    assert st == 404


async def test_refusals(penv):
    for name, data, status, code in (("x", b"<svg/>", 422, "not_a_picture"), ("../x", png(), 422, "invalid_name"),
                                     ("x", b"\0" * (8 * 1024 * 1024 + 1), 413, "too_large"),
                                     ("x", b"", 400, "bad_request")):
        st, d = await upload(penv, name, data)
        assert (st, d["error"]["code"]) == (status, code), name
    r = await penv.client.post("/api/v1/pictures", json={"name": "x"}, headers=penv.hdr())
    assert r.status == 415
    st, d = await upload(penv, "x", png(), headers={})          # no CSRF token
    assert st == 403
    assert penv.store.pictures.list() == []


async def test_viewers_cannot_upload(penv):
    penv.add_user("view", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer
    c2 = TestClient(TestServer(penv.app))
    await c2.start_server()
    try:
        await penv.login("view", "viewer-password-1", client=c2)
        r = await c2.post("/api/v1/pictures", data=form("x", png()), headers=penv.hdr())
        assert r.status == 403
        assert (await c2.get("/api/v1/pictures")).status == 200
    finally:
        await c2.close()
