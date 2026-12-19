"""The generic read-only ``choices`` hook (issue #50) and its Home Assistant lists: the plugin's answer, the
admin-only endpoint with the unsaved form and typed secrets, redacted errors, nothing written to the source."""

from __future__ import annotations

import json

import pytest

from ttywall.plugins.base import Plugin
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from tests.plugins.fakes.ha import FakeHA
from tests.plugins.harness import Harness
from tests.plugins.test_s2_web import call
from tests.web.conftest import env  # noqa: F401
from tests.web.test_m10 import wire

TOKEN = "choices-marker-token-7733"


@pytest.fixture
async def wenv(env):  # noqa: F811
    sch, sess = await wire(env)
    yield env
    await sch.stop()


@pytest.fixture
async def ha():
    f = FakeHA(token=TOKEN)
    f.url = await f.start()
    yield f
    await f.stop()


def test_base_has_no_choices_and_schema_marks_fields():
    props = HomeAssistantPlugin.config_schema["properties"]
    assert {k for k, v in props.items() if v.get("x-ttywall", {}).get("choices")} == {
        "display_label", "alert_label", "entities", "strip_entities", "weather_entity"}
    assert HomeAssistantPlugin.choices is not Plugin.choices


async def test_plugin_lists_entities_labels_weather(ha):
    p = HomeAssistantPlugin()
    h = Harness(p, {"url": ha.url}, {"token": TOKEN})
    ents = await p.choices(h.ctx, "entities")
    by = {c["value"]: c for c in ents}
    t = by["sensor.office_temperature"]
    assert t["group"] == "sensor" and "21.46" in t["detail"] and "°C" in t["detail"]
    assert t["facets"]["area"] == ["Office"] and "ttywall" in t["facets"]["label"]
    assert by["sensor.office_humidity"]["facets"]["area"] == ["Office"]  # through the device
    assert "light.hidden_lamp" in by and by["light.hidden_lamp"]["label"] == "Lamp"  # unlabelled ones too
    assert [c["value"] for c in await p.choices(h.ctx, "weather")] == ["weather.home"]
    assert {c["value"] for c in await p.choices(h.ctx, "labels")} >= {"ttywall", "ttywall-alert"}
    with pytest.raises(NotImplementedError):
        await p.choices(h.ctx, "nope")
    assert ha.violations == []


async def test_endpoint_unsaved_form_admin_only_and_redacted(wenv, ha):
    e = wenv
    body = {"type": "homeassistant", "field": "entities", "config": {"url": ha.url}, "secrets": {"token": TOKEN}}
    st, b = await call(e, "post", "plugins/new1/choices", body)
    d = json.loads(b)
    assert st == 200 and TOKEN not in b
    assert any(c["value"] == "weather.home" for c in d["choices"])
    assert e.settings.get_object("plugins", "new1") is None  # nothing saved
    # a wrong token: 502 and the message never shows it
    st, b = await call(e, "post", "plugins/new1/choices", {**body, "secrets": {"token": "wrong-token-4411"}})
    assert st == 502 and "wrong-token-4411" not in b and TOKEN not in b
    # unknown field / type without lists
    assert (await call(e, "post", "plugins/new1/choices", {**body, "field": "interval"}))[0] == 404
    st, b = await call(e, "post", "plugins/new1/choices", {"type": "selftest", "field": "x", "config": {}})
    assert st == 404
    # listed in the type documents
    types = {t["type"]: t for t in json.loads((await call(e, "get", "plugin-types"))[1])["types"]}
    assert types["homeassistant"]["has_choices"] is True and types["selftest"]["has_choices"] is False
    assert ha.violations == []


async def test_endpoint_is_admin_only(wenv, ha):
    from aiohttp.test_utils import TestClient, TestServer

    e = wenv
    e.add_user("viewer1", "viewer", "viewer-password-1")
    vc = TestClient(TestServer(e.app))
    await vc.start_server()
    try:
        d = await e.login("viewer1", "viewer-password-1", client=vc)
        body = {"type": "homeassistant", "field": "entities", "config": {"url": ha.url}, "secrets": {"token": TOKEN}}
        r = await vc.post("/api/v1/plugins/x/choices", json=body, headers={"X-CSRF-Token": d["csrf_token"]})
        assert r.status == 403
    finally:
        await vc.close()
    assert ha.connections == 0


async def test_endpoint_stored_source_uses_its_secret_only_for_same_type(wenv, ha):
    e = wenv
    st, _ = await call(e, "post", "plugins", {"id": "hastored", "type": "homeassistant", "config": {"url": ha.url},
                                              "secrets": {"token": TOKEN}})
    assert st in (200, 201)
    # the saved form without a typed token: the stored one is used, and never returned
    st, b = await call(e, "post", "plugins/hastored/choices",
                       {"type": "homeassistant", "field": "labels", "config": {"url": ha.url}})
    assert st == 200 and TOKEN not in b
    assert {c["value"] for c in json.loads(b)["choices"]} >= {"ttywall"}
    before = e.settings.get_object("plugins", "hastored").doc
    st, b = await call(e, "post", "plugins/hastored/choices",
                       {"type": "homeassistant", "field": "entities", "config": {"url": ha.url}})
    assert st == 200 and e.settings.get_object("plugins", "hastored").doc == before  # nothing changed


async def test_endpoint_bad_plugin_answer_is_502(wenv, ha, monkeypatch):
    async def bad(self, ctx, field):
        return None

    monkeypatch.setattr(HomeAssistantPlugin, "choices", bad)
    body = {"type": "homeassistant", "field": "entities", "config": {"url": ha.url}, "secrets": {"token": TOKEN}}
    st, b = await call(wenv, "post", "plugins/new2/choices", body)
    assert st == 502 and TOKEN not in b
