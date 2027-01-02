"""hfprop plugin against a fake HAMQSL solar feed (synthetic values; no callsign or locator exists in the plugin)."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.fakes.hfprop import XML, FakeHamqsl
from tests.plugins.fakes.swpc import FakeSwpc, documents as swpc_documents
from tests.plugins.harness import T0, Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins._swpc import PRODUCTS, xray_class
from ttywall.plugins.hfprop import HfPropPlugin, parse_xml, xray_flux
from ttywall.render import hfpropmodel
from ttywall.render.term import LINUX


@pytest.fixture
async def hq():
    f = FakeHamqsl()
    await f.start()
    yield f
    await f.stop()


async def poll(hq, **config):
    h = Harness(HfPropPlugin(), {"url": hq.url, **config})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(HfPropPlugin.config_schema)
    validate_options(HfPropPlugin, {"id": "h", "type": "hfprop", "warn_kp": 5, "warn_xray": "M5", "interval": "1h"})
    for bad in ({"warn_kp": 10}, {"warn_xray": "Z9"}, {"callsign": "N0CALL"}, {"grid": "JJ00aa"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HfPropPlugin, {"id": "h", "type": "hfprop", **bad})
    assert not HfPropPlugin.secrets


def test_xray_class():
    assert xray_flux("M1.2") == ("M1.2", pytest.approx(1.2e-5))
    assert xray_flux("x10") == ("X10", pytest.approx(1e-3))
    assert xray_flux("No Report") is None


async def test_healthy_facts_and_items_nothing_is_a_problem(hq):
    snap = await poll(hq)
    k = by_key(snap)
    assert snap.facts["sfi"] == 142 and snap.facts["ssn"] == 96 and snap.facts["a"] == 8 and snap.facts["k"] == 3
    assert snap.facts["credit"] == "HAMQSL.com" and snap.facts["credit_required"] is True     # #805
    assert snap.facts["xray"] == "C2.3" and snap.facts["solarwind"] == 412.5
    assert snap.facts["bz"] == -3.1 and "muf" not in snap.facts and "k_night" not in snap.facts  # "No Report" is absent
    assert snap.facts["band_80m_40m_day"] == 1 and snap.facts["band_30m_20m_day"] == 2 and snap.facts["band_12m_10m_night"] == 0
    assert set(k) >= {"solar/k", "solar/xray", "solar/sfi", "band/80m-40m", "band/12m-10m", "vhf/E-Skip/europe"}
    assert k["band/17m-15m"].labels["day"] == "good" and k["band/17m-15m"].labels["night"] == "poor"
    assert all(i.severity is Severity.OK for i in snap.items)


async def test_thresholds_appear_and_clear(hq):
    k = by_key(await poll(hq, warn_kp=3, crit_kp=6, warn_xray="M1"))
    assert k["solar/k"].severity is Severity.WARN and k["solar/xray"].severity is Severity.OK
    hq.xml = XML.replace("<kindex>3</kindex>", "<kindex>7</kindex>").replace("C2.3", "X1.4")
    k = by_key(await poll(hq, warn_kp=3, crit_kp=6, warn_xray="M1", crit_xray="X1"))
    assert k["solar/k"].severity is Severity.CRIT and k["solar/xray"].severity is Severity.CRIT
    hq.xml = XML
    k = by_key(await poll(hq, warn_kp=5, warn_xray="M1"))
    assert all(i.severity is Severity.OK for i in k.values())


async def test_no_auth_failed_and_unreachable(hq):
    hq.status = 403
    with pytest.raises(ConnectionError) as e:
        await poll(hq)
    assert not isinstance(e.value, AuthError)
    hq.status = 200
    await hq.stop()
    with pytest.raises(Exception):
        await poll(hq)


async def test_malformed_answers(hq):
    for bad in ("not xml", "<solar></solar>", "<html><body>hi</body></html>", ""):
        hq.xml = bad
        with pytest.raises(ValueError):
            await poll(hq)


async def test_doctype_and_entities_are_refused(hq):
    hq.xml = '<?xml version="1.0"?><!DOCTYPE solar [<!ENTITY a "aaaa">]><solar><solardata><solarflux>&a;</solarflux></solardata></solar>'
    with pytest.raises(ValueError, match="refused"):
        await poll(hq)
    with pytest.raises(ValueError):
        parse_xml(hq.xml.encode())


async def test_untrusted_values_are_cleaned_and_bounded(hq):
    hq.xml = XML.replace("Quiet", "Qu\u00e9\u202eiet" + "x" * 200).replace("Fair</band>", "Excellent</band>", 1).replace(
        'name="E-Skip"', 'name="E\u202e-Skip"').replace("<solarflux>142", "<solarflux>9999999")
    snap = await poll(hq)
    assert snap.facts["geomag"].isascii() and len(snap.facts["geomag"]) <= 40
    assert "sfi" not in snap.facts and "band/80m-40m" in by_key(snap)  # the unknown quality word is skipped
    assert snap.facts.get("band_80m_40m_day") is None
    assert all(i.key.isascii() and i.title.isascii() for i in snap.items)


async def test_rows_from_one_answer_are_capped_and_unique(hq):
    many = "".join(f'<band name="{n}m" time="day">Good</band>' for n in range(1, 60))
    vhf = "".join(f'<phenomenon name="x/{n}" location="a">Open</phenomenon>' for n in range(40))
    vhf += '<phenomenon name="E-Skip" location="europe">Open</phenomenon>'
    hq.xml = XML.replace("</calculatedconditions>", many + "</calculatedconditions>").replace(
        "</calculatedvhfconditions>", vhf + "</calculatedvhfconditions>")
    snap = await poll(hq)
    keys = [i.key for i in snap.items]
    assert len(keys) == len(set(keys))
    assert sum(1 for k in keys if k.startswith("band/")) == 16 and sum(1 for k in keys if k.startswith("vhf/")) == 16
    assert all(k.count("/") == 2 for k in keys if k.startswith("vhf/"))


async def test_read_only_polite_and_test_method(hq):
    await poll(hq)
    assert hq.violations == [] and all(m == "GET" for m, _ in hq.requests) and hq.count() == 1
    h = Harness(HfPropPlugin(), {"url": hq.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 4 band groups, SFI 142"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(hq):
    snap = await poll(hq, warn_kp=3, warn_xray="C1")
    v = view_of(snap)
    check_golden("hfprop_bands", HfPropPlugin.widgets["bands"]({}), v)
    check_golden("hfprop_solar", HfPropPlugin.widgets["solar"]({}), v)
    check_golden("hfprop_problems", HfPropPlugin.widgets["problems"]({}), v)


def test_widgets_survive_empty_and_tiny_views():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    for name in ("bands", "solar"):
        for w, h in ((40, 8), (1, 1), (0, 0)):
            render(HfPropPlugin.widgets[name]({}), view_of(Snapshot()), w, h, LINUX)
            render(HfPropPlugin.widgets[name]({}), view_of(Snapshot(facts={"k": 2, "sfi": 1})), w, h, LINUX)


async def test_no_secret_exists_and_nothing_personal_is_logged(hq, caplog):
    """No callsign or locator is read: a marker in the (ignored) environment of the test never shows up in logs or facts."""
    import json
    import logging
    caplog.set_level(logging.DEBUG)
    snap = await poll(hq)
    blob = json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts), default=str) + caplog.text
    assert "N0CALL" not in blob and not HfPropPlugin.secrets


async def test_polls_inside_an_hour_reuse_the_last_answer(hq):
    """HAMQSL asks for at most hourly polling: a shorter interval reuses the answer, thresholds still apply."""
    clock = [1000.0]
    h = Harness(HfPropPlugin(now=lambda: clock[0]), {"url": hq.url, "warn_kp": 3})
    try:
        assert by_key(await h.plugin.poll(h.ctx))["solar/k"].severity is Severity.WARN
        hq.xml = XML.replace("<kindex>3</kindex>", "<kindex>7</kindex>")
        clock[0] += 600
        snap = await h.plugin.poll(h.ctx)
        assert hq.count() == 1 and snap.facts["k"] == 3
        clock[0] += 3000
        snap = await h.plugin.poll(h.ctx)
        assert hq.count() == 2 and snap.facts["k"] == 7
        await h.plugin.test(h.ctx)
        assert hq.count() == 3
    finally:
        await h.sessions.close()


@pytest.fixture
async def swpc():
    f = FakeSwpc()
    await f.start()
    yield f
    await f.stop()
    assert not f.violations


async def test_swpc_extras_are_opt_in(hq, swpc):
    snap = await poll(hq, swpc_url=swpc.url)
    assert swpc.requests == [] and "f107" not in snap.facts


async def test_swpc_extras_are_facts_on_the_widget_and_the_page_model(hq, swpc):
    h = Harness(HfPropPlugin(now=lambda: T0), {"url": hq.url, "swpc": True, "swpc_url": swpc.url})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    f = snap.facts
    assert (f["f107"], f["f107_mean90"], f["f107_forecast_1"], f["f107_forecast_3"]) == (142, 131, 145, 150)
    assert (f["swpc_ssn"], f["goes_xray"], f["goes_xray_peak"], f["drap_mhz"]) == (96, "C2.3", "M4.2", 12.4)
    assert f["sfi"] == 142 and f["credit"] == "HAMQSL.com"
    assert all(i.severity is Severity.OK for i in snap.items)
    text = render(HfPropPlugin.widgets["solar"]({}), view_of(snap), 60, 12, LINUX)
    for word in ("10.7  142", "145 148 150", "GOES  C2.3", "12.4 MHz", "HAMQSL.com, NOAA SWPC"):
        assert word in text
    small = render(HfPropPlugin.widgets["solar"]({}), view_of(snap), 40, 8, LINUX)
    for word in ("145 148 150", "12.4 MHz", "HAMQSL.com, NOAA SWPC"):  # nothing cut, the sources still named
        assert word in small
    m = hfpropmodel.model(view_of(snap), T0)
    assert (m.f107, m.f107_forecast, m.goes_xray, m.drap_mhz) == (142, (145, 148, 150), "C2.3", 12.4)


async def test_one_broken_or_old_swpc_product_leaves_the_rest(hq, swpc):
    swpc.broken.add("/json/goes/primary/xrays-6-hour.json")
    swpc.docs["/text/drap_global_frequencies.txt"] = "<html>moved</html>"
    swpc.docs.pop("/json/predicted_f107cm_flux.json")
    h = Harness(HfPropPlugin(now=lambda: T0), {"url": hq.url, "swpc": True, "swpc_url": swpc.url})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    keys = by_key(snap)
    assert {"swpc/xray", "swpc/drap", "swpc/forecast"} <= set(keys) and keys["swpc/xray"].severity is Severity.UNKNOWN
    assert "goes_xray" not in snap.facts and "drap_mhz" not in snap.facts
    assert snap.facts["f107"] == 142 and snap.facts["swpc_ssn"] == 96 and snap.facts["sfi"] == 142


def test_old_swpc_values_are_left_out():
    docs = swpc_documents()
    for name, _, path, _, parse in PRODUCTS:
        assert parse(docs[path].encode(), T0), name
        assert parse(docs[path].encode(), T0 + 4 * 86400) == {}, name
        with pytest.raises(ValueError):
            parse(b"<html></html>", T0)


def test_xray_class_of_a_flux():
    assert [xray_class(v) for v in (3e-9, 2.34e-6, 9.96e-7, 1.5e-3)] == ["A0.3", "C2.3", "C1.0", "X15.0"]


async def test_swpc_answers_are_reused(hq, swpc):
    clock = [T0]
    h = Harness(HfPropPlugin(now=lambda: clock[0]), {"url": hq.url, "swpc": True, "swpc_url": swpc.url})
    try:
        await h.plugin.poll(h.ctx)
        clock[0] += 60
        await h.plugin.poll(h.ctx)
        assert len(swpc.requests) == 5
        clock[0] += 400
        await h.plugin.poll(h.ctx)
        assert len(swpc.requests) == 7  # the X-ray flux and D-RAP only
        await h.plugin.test(h.ctx)
        assert len(swpc.requests) == 12
    finally:
        await h.sessions.close()
