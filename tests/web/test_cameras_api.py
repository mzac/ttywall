"""``GET /api/v1/cameras`` and the camera page in the page editor's API (docs/plugins/camera.md): roles, no picture, no
URL and no credential in any answer, round trip of the page, the preview draws labelled tiles and never a picture."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from tests.control.helpers import make_config
from tests.web.conftest import PRESET, build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core.cameras import CameraFrame, CameraState
from ttywall.core.state import Snapshot

SECRET = "hunter2-camera-password"
URL = f"rtsp://viewer:{SECRET}@192.0.2.50/stream1"


class FakeHub:
    def __init__(self):
        self.states = {}

    def peek(self, source, camera):
        return self.states.get((source, camera))


@pytest.fixture
async def cenv():
    cfg = build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": [f"Driveway = {URL}", "Porch = https://192.0.2.51/snap.jpg"]},
                    {"id": "ha", "type": "homeassistant", "url": "http://192.0.2.60:8123", "token": SECRET},
                    {"id": "clk", "type": "clock"}],
        "displays": {"desk-1": {}},
        "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": []}},
    })
    e = await build_env(config=cfg)
    await e.login()
    e.store.publish("cams", Snapshot(facts={"camera/Driveway/name": "Driveway", "camera/Driveway/input": "rtsp",
                                            "camera/Porch/name": "Porch", "camera/Porch/input": "snapshot"}))
    e.store.publish("ha", Snapshot(facts={"camera/camera.front_door/name": "Front door", "entity/sensor.x/name": "Not a camera"}))
    e.store.publish("clk", Snapshot(facts={"camera/oops/name": "A clock has no cameras"}))
    hub = FakeHub()
    now = time.time()
    hub.states[("cams", "Driveway")] = CameraState(frame=CameraFrame(object(), now - 12, (1280, 720), 1, 5))
    hub.states[("cams", "Porch")] = CameraState(error="timeout")
    e.registry.cameras = hub
    yield e
    await e.client.close()
    e.settings.close()


async def test_list_cameras(cenv):
    st, d = await call(cenv, "get", "cameras")
    assert st == 200
    by = {(c["source"], c["camera"]): c for c in d["cameras"]}
    assert set(by) == {("cams", "Driveway"), ("cams", "Porch"), ("ha", "camera.front_door")}   # not clk, not entities
    assert by[("cams", "Driveway")]["kind"] == "stream" and by[("cams", "Porch")]["kind"] == "snapshot"
    assert by[("ha", "camera.front_door")]["kind"] == "ha" and by[("ha", "camera.front_door")]["label"] == "Front door"
    s = by[("cams", "Driveway")]["state"]
    assert s["ok"] is True and (s["width"], s["height"]) == (1280, 720) and 10 <= d["now"] - s["last_picture_at"] <= 20
    assert by[("cams", "Porch")]["state"]["ok"] is False and by[("cams", "Porch")]["state"]["error"] == "timeout"
    assert by[("ha", "camera.front_door")]["state"]["ok"] is None   # not fetched now


async def test_no_url_credential_or_image_in_answers(cenv):
    r = await cenv.client.get("/api/v1/cameras", headers=cenv.hdr())
    raw = await r.read()
    assert r.headers["Content-Type"].startswith("application/json")
    text = raw.decode()
    for bad in (SECRET, "192.0.2.", "rtsp", "http", "viewer", "@"):
        assert bad not in text, bad
    for c in json.loads(text)["cameras"]:
        assert set(c) == {"source", "camera", "label", "kind", "state"}
        assert set(c["state"]) == {"ok", "last_picture_at", "width", "height", "error"}
    # there is no endpoint that serves a picture
    for path in ("/api/v1/cameras/cams/Driveway", "/api/v1/cameras/cams/Driveway/image", "/api/v1/cameras/image"):
        assert (await cenv.client.get(path, headers=cenv.hdr())).status in (404, 405)


async def test_roles(cenv):
    cenv.add_user("view", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer
    c2 = TestClient(TestServer(cenv.app))
    await c2.start_server()
    try:
        d = await cenv.login("view", "viewer-password-1", client=c2)
        r = await c2.get("/api/v1/cameras")
        assert r.status == 200 and len((await r.json())["cameras"]) == 3
        r = await c2.post("/api/v1/cameras", headers={"X-CSRF-Token": d["csrf_token"]}, json={})
        assert r.status in (403, 404, 405)
    finally:
        await c2.close()
    anon = TestClient(TestServer(cenv.app))
    await anon.start_server()
    try:
        assert (await anon.get("/api/v1/cameras")).status == 401
    finally:
        await anon.close()
    tok = cenv.add_token("read")
    r = await cenv.client.get("/api/v1/cameras", headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 200


async def test_camera_page_round_trip_and_preview(cenv):
    page = {"grid": {"cols": 12, "rows": 12}, "boxes": [], "title": "Cameras",
            "graphics": {"scene": "cameras", "layout": "2x2", "fit": "fill", "interval": 3, "captions": False,
                         "tolerance": 12,          # a key the form does not know: kept
                         "cameras": ["cams/Driveway", {"camera": "cams/Porch", "label": "Front porch", "rotate": 90,
                                                       "crop": [10, 10, 50, 50], "interval": 5, "caption": False},
                                     {"source": "ha", "camera": "camera.front_door"}]}}
    st, d = await call(cenv, "put", "pages/cams", page)
    assert st in (200, 201), d
    got = cenv.settings.get_object("pages", "cams").doc
    assert got["graphics"] == page["graphics"] and got["graphics"]["tolerance"] == 12
    st, d = await call(cenv, "put", "pages/cams", {**page, "graphics": {**page["graphics"], "cameras": [
        {"camera": "cams/Porch", "rotate": 45}]}})
    assert st == 422 and "rotate" in d["error"]["message"]
    # the preview: labelled tiles in the scene's layout, text cells only
    st, d = await call(cenv, "post", "pages/preview", {"page": page, "cols": 120, "rows": 33})
    assert st == 200 and set(d) >= {"lines", "palette", "cols", "rows"}
    text = "\n".join("".join(r[0] for r in line) for line in d["lines"])
    assert "Front porch" in text and "Driveway" in text and "front_door" in text and "[camera]" in text
    assert "rotate 90" in text and "every 5s" in text
    assert "image" not in json.dumps(d).lower() and "data:" not in json.dumps(d)


async def test_show_on_display_command_goes_to_the_controller(cenv):
    calls = []
    cenv.ctx.controller = SimpleNamespace(set_camera=lambda d, c, s: calls.append((d, c, s)),
                                          clear_camera=lambda d: None)
    row, _ = cenv.ctx.displays.create("wall-c", actor="t")
    cenv.ctx.hub = SimpleNamespace(connected=lambda d: True)
    st, d = await call(cenv, "post", f"displays/{row.id}/command", {"command": "camera", "camera": "cams/Driveway", "seconds": 30})
    assert st == 200 and calls == [(row.id, "cams/Driveway", 30)]


async def test_custom_layout_round_trip_refusals_and_preview(cenv):
    """layout custom through the web API: stored as sent, overlapping / outside / missing places refused with the
    entry's path (PUT and YAML import alike), the preview draws the placeholders at the places in reading order."""
    g = {"scene": "cameras", "layout": "custom", "grid": [6, 4], "tolerance": 12,
         "cameras": [{"camera": "cams/Porch", "at": [2, 0, 4, 4]}, {"camera": "cams/Driveway", "at": [0, 0, 2, 2]}]}
    page = {"grid": {"cols": 12, "rows": 12}, "boxes": [], "graphics": g}
    st, d = await call(cenv, "put", "pages/yard", page)
    assert st in (200, 201), d
    assert cenv.settings.get_object("pages", "yard").doc["graphics"] == g
    bad = [({"at": [1, 0, 2, 2]}, "cameras.1.at: overlaps"), ({"at": [5, 0, 2, 2]}, "cameras.1.at: outside the 6x4 grid"),
           ({}, "cameras.1.at: layout custom needs a place")]
    for extra, msg in bad:
        cams = [g["cameras"][0], {"camera": "cams/Driveway", **extra}]
        st, d = await call(cenv, "put", "pages/yard", {**page, "graphics": {**g, "cameras": cams}})
        assert st == 422 and msg in d["error"]["message"], d
    st, d = await call(cenv, "put", "pages/yard", {**page, "graphics": {**g, "grid": [30, 4]}})
    assert st == 422 and "grid" in d["error"]["message"]
    import yaml
    doc = {"pages": {"imp": {"graphics": {**g, "cameras": [g["cameras"][0], {"camera": "cams/Driveway", "at": [3, 1, 1, 1]}]}}}}
    r = await cenv.client.post("/api/v1/config/import", json={"yaml": yaml.safe_dump(doc), "dry_run": True}, headers=cenv.hdr())
    assert r.status >= 400 and "pages.imp.graphics.cameras.1.at: overlaps" in await r.text()
    assert cenv.settings.get_object("pages", "imp") is None
    # the stored page is unchanged by the refusals; the preview numbers the tiles row by row
    assert cenv.settings.get_object("pages", "yard").doc["graphics"] == g
    st, d = await call(cenv, "post", "pages/preview", {"page": page, "cols": 120, "rows": 33})
    assert st == 200
    rows = ["".join(c[0] for c in line) for line in d["lines"]]
    text = "\n".join(rows)
    assert "1 Driveway" in text and "2 Porch" in text and "[camera]" in text
    top = next(i for i, r in enumerate(rows) if "1 Driveway" in r)
    assert rows[top].index("1 Driveway") < rows[top].index("2 Porch")   # Driveway on the left, Porch to its right
