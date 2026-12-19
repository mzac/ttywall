"""nut plugin against a fake upsd (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.nut import FakeNut
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.nut import NutPlugin

NOW = 1_800_000_000.0


@pytest.fixture
async def nut():
    f = FakeNut()
    await f.start()
    yield f
    await f.stop()


def mk(f: FakeNut, password: str | None = None, **config):
    cfg = {"host": f.host, "port": f.port, "timeout": 2, **config}
    return Harness(NutPlugin(), cfg, {"password": password} if password else {})


async def poll(f: FakeNut, password: str | None = None, **config):
    h = mk(f, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(NutPlugin.config_schema)
    validate_options(NutPlugin, {"id": "n", "type": "nut", "host": "nut.example.net", "ups": ["ups-rack"],
                                 "username": "mon", "password_env": "NUT_PW"})
    for bad in ({"id": "n", "type": "nut"}, {"id": "n", "type": "nut", "host": "h", "password": "clear"},
                {"id": "n", "type": "nut", "host": "h", "port": 0}, {"id": "n", "type": "nut", "host": "h", "ups": ["a b"]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(NutPlugin, bad)
    assert NutPlugin.api == 1 and set(NutPlugin.secrets) == {"password"}


async def test_online_is_all_ok_and_only_reads(nut):
    snap = await poll(nut)
    assert all(i.severity is Severity.OK for i in snap.items)
    f = snap.facts["ups"][0]
    assert (f["name"], f["charge"], f["load"], f["runtime"]) == ("ups-rack", 100.0, 23.0, 1800.0)
    assert nut.commands == ["LIST UPS", "LIST VAR ups-rack", "LOGOUT"] and nut.violations == []
    assert snap.facts["strip"] == "100% 30m"


async def test_strip_text_on_battery(nut):
    nut.ups["ups-rack"].update({"ups.status": "OB DISCHRG", "battery.charge": "71"})
    assert (await poll(nut)).facts["strip"] == "on battery 71% 30m"
    nut.ups["ups-rack"].update({"battery.runtime": "5399"})  # 89 minutes: rounded down, never more than is left
    assert (await poll(nut)).facts["strip"] == "on battery 71% 1h"


async def test_on_battery_is_critical_and_clears(nut):
    nut.ups["ups-rack"].update({"ups.status": "OB DISCHRG", "battery.charge": "71"})
    p = by_key(await poll(nut))["ups-rack/power"]
    assert p.severity is Severity.CRIT and "on battery" in p.detail and "71%" in p.detail
    nut.ups["ups-rack"]["ups.status"] = "OL"
    assert by_key(await poll(nut))["ups-rack/power"].severity is Severity.OK


async def test_low_and_replace_battery(nut):
    nut.ups["ups-rack"]["ups.status"] = "OB LB"
    assert by_key(await poll(nut))["ups-rack/battery"].severity is Severity.CRIT
    nut.ups["ups-rack"]["ups.status"] = "OL RB"
    assert by_key(await poll(nut))["ups-rack/battery"].severity is Severity.WARN
    assert by_key(await poll(nut, severity={"replace_battery": "info"}))["ups-rack/battery"].severity is Severity.INFO


async def test_load_threshold(nut):
    nut.ups["ups-rack"]["ups.load"] = "85"
    assert by_key(await poll(nut))["ups-rack/load"].severity is Severity.WARN
    assert by_key(await poll(nut, load_warn=90))["ups-rack/load"].severity is Severity.OK


async def test_stale_driver_data_warns(nut):
    nut.stale.add("ups-rack")
    snap = await poll(nut)
    assert by_key(snap)["ups-rack/data"].severity is Severity.WARN and snap.facts["ups"][0]["stale"]


async def test_driver_not_connected_is_stale_for_that_ups_only(nut):
    nut.ups["ups-desk"] = {"ups.status": "OB"}
    nut.no_driver.add("ups-rack")
    k = by_key(await poll(nut))
    assert k["ups-rack/data"].severity is Severity.WARN and "driver" in k["ups-rack/data"].detail
    assert k["ups-desk/power"].severity is Severity.CRIT


async def test_filter_and_unknown_ups(nut):
    nut.ups["ups-desk"] = {"ups.status": "OL"}
    snap = await poll(nut, ups=["ups-desk"])
    assert [u["name"] for u in snap.facts["ups"]] == ["ups-desk"]
    with pytest.raises(ValueError, match="no UPS named"):
        await poll(nut, ups=["nope"])


async def test_login_and_wrong_password_never_leak_the_secret(nut, caplog):
    caplog.set_level(logging.DEBUG)
    nut.user = "mon"
    snap = await poll(nut, "synthetic-nut-pw-0001", username="mon")
    assert snap.facts["count"] == 1 and nut.commands[:2] == ["USERNAME mon", "PASSWORD ***"]
    with pytest.raises(AuthError) as e:
        await poll(nut, "wrong-marker-pw-9999", username="mon")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text
    with pytest.raises(ValueError):
        await poll(nut, "bad pw\nLIST UPS", username="mon")
    assert nut.violations == []


async def test_access_denied_without_login_is_an_auth_error(nut):
    nut.user = "mon"
    with pytest.raises(AuthError):
        await poll(nut)


async def test_unreachable_and_hanging_server(nut):
    h = mk(nut)
    nut.hang = True
    try:
        with pytest.raises(ConnectionError, match="timeout"):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    port = nut.port
    await nut.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await poll(nut)


async def test_malformed_answer_raises_nothing_invented(nut):
    del nut.ups["ups-rack"]["ups.status"]
    with pytest.raises(ValueError):
        await poll(nut)
    nut.ups.clear()
    with pytest.raises(ValueError, match="no UPS"):
        await poll(nut)


async def test_test_method(nut):
    h = mk(nut)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 1 UPS: ups-rack"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(nut):
    nut.ups["ups-rack"].update({"ups.status": "OB DISCHRG", "battery.charge": "62", "battery.runtime": "540",
                                "ups.load": "85"})
    nut.ups["ups-desk"] = {"ups.status": "OL RB", "battery.charge": "100", "ups.load": "10"}
    view = view_of(await poll(nut), now=NOW)
    for name in ("summary", "ups", "problems"):
        check_golden(f"nut_{name}", NutPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(nut):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(nut)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in NutPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
