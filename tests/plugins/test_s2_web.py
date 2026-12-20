"""The S2 plugins added as sources through the M10 web API, the way the form does it: options from
``config_schema``, the secret in ``secrets`` (stored encrypted, never returned), running at once, "Test" answering,
removed again. Every request the plugin made is a read (the fakes' ``violations``); no secret in any answer."""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.plugins.fakes.alerts import FakeAlerts
from tests.plugins.fakes.httpjson import FakeHttpJson
from tests.plugins.fakes.icinga import FakeIcinga
from tests.plugins.fakes.librenms import FakeLibreNMS
from tests.plugins.fakes.loki import FakeLoki
from tests.plugins.fakes.prometheus import FakePrometheus
from tests.plugins.fakes.tailscale import FakeTailscale
from tests.plugins.fakes.talosctl import FakeTalos
from tests.plugins.fakes.unifi import FakeUnifi
from tests.web.conftest import env  # noqa: F401 - the web environment fixture
from tests.web.test_m10 import wire

S2 = ("icinga", "unifi", "librenms", "tailscale", "talos", "alerts", "promql", "http_json", "logql")


@pytest.fixture
async def wenv(env):  # noqa: F811
    sch, sess = await wire(env)
    yield env
    await sch.stop()
    await sess.close()


async def call(e, method, path, body=None):
    r = await getattr(e.client, method)("/api/v1/" + path, json=body, headers=e.hdr())
    return r.status, await r.text()


async def _fake(kind: str, d):
    """(fake, config, secrets, fact that shows data arrived)."""
    if kind == "icinga":
        f = FakeIcinga(password="web-marker-icinga-5151")
        await f.start()
        return f, {"url": f.url, "username": f.user}, {"password": f.password}, "hosts_up"
    if kind == "unifi":
        f = FakeUnifi("web-marker-unifi-5151")
        await f.start()
        return f, {"url": f.url}, {"api_key": f.key}, "devices"
    if kind == "librenms":
        f = FakeLibreNMS("web-marker-nms-5151")
        await f.start()
        return f, {"url": f.url, "port_watch": ["core*/Ethernet1"]}, {"token": f.token}, "devices"
    if kind == "tailscale":
        f = FakeTailscale(client_secret="web-marker-ts-5151")
        await f.start()
        return f, {"client_id": f.client_id, "api_base": f.url, "infra_tags": ["tag:infra"]}, \
            {"client_secret": f.client_secret}, "devices"
    if kind == "alerts":
        f = FakeAlerts("web-marker-alerts-5151")
        f.fire("HostDown", "critical")
        await f.start()
        return f, {"url": f.url}, {"token": f.token}, "alerts"
    if kind == "promql":
        f = FakePrometheus("web-marker-prom-5151")
        f.set("cpu", ({"instance": "node1"}, 12.5))
        await f.start()
        return f, {"url": f.url, "queries": ["cpu | unit=% warn=70 rows=instance | cpu"]}, {"token": f.token}, "cpu"
    if kind == "logql":
        f = FakeLoki("web-marker-loki-5151")
        f.set("sum(count_over_time({app=\"web\"}[5m]))", ("scalar", 3))
        await f.start()
        return f, {"url": f.url, "queries": ['errors | warn=5 | sum(count_over_time({app="web"}[5m]))']}, \
            {"token": f.token}, "errors"
    if kind == "http_json":
        f = FakeHttpJson("web-marker-json-5151")
        await f.start()
        return f, {"base_url": f.url, "auth": "bearer", "endpoints": ["stats /api/stats"],
                   "values": ["stats temp /temp unit=C warn=60"]}, {"token": f.token}, "stats_temp"
    f = FakeTalos(d)
    return f, {"talosconfig_path": str(f.config), "binary": str(f.script), "nodes": ["192.0.2.11", "192.0.2.21"]}, {}, \
        "nodes_reachable"


@pytest.mark.parametrize("kind", S2)
async def test_added_tested_running_and_removed_through_the_web_api(wenv, dev_tmp, kind):
    e = wenv
    st, body = await call(e, "get", "plugin-types")
    types = {t["type"]: t for t in json.loads(body)["types"]}
    assert kind in types and types[kind]["has_test"] is True and types[kind]["config_schema"]["properties"]
    fake, config, secrets, fact = await _fake(kind, dev_tmp)
    try:
        # the unsaved form can be tested before it is saved
        st, t = await call(e, "post", f"plugins/{kind}1/test", {"type": kind, "config": config, "secrets": secrets})
        assert st == 200 and json.loads(t)["ok"] is True, t
        st, d = await call(e, "post", "plugins", {"id": f"{kind}1", "type": kind, "config": config, "secrets": secrets})
        assert st == 201, d
        assert {s["name"] for s in json.loads(d)["secrets"] if s["set"]} == set(secrets)
        end = asyncio.get_running_loop().time() + 8
        while fact not in e.store.view(f"{kind}1").facts:
            assert asyncio.get_running_loop().time() < end, e.store.view(f"{kind}1").status
            await asyncio.sleep(0.05)
        st, t = await call(e, "post", f"plugins/{kind}1/test", {})
        assert st == 200 and json.loads(t)["ok"] is True and json.loads(t)["message"].startswith("connected"), t
        answers = [d, t]
        for path in ("plugins", f"plugins/{kind}1", "config/export", "config/history", "audit"):
            answers.append((await call(e, "get", path))[1])
        v = e.store.view(f"{kind}1")
        answers.append(repr(v.items) + json.dumps(dict(v.facts), default=str) + str(v.status.last_error))
        for value in secrets.values():
            assert value not in "\n".join(answers)
        # a wrong secret typed into the form: the Test fails and does not repeat it
        if secrets:
            name = next(iter(secrets))
            st, t = await call(e, "post", f"plugins/{kind}1/test", {"secrets": {name: "typed-wrong-5151"}})
            assert json.loads(t)["ok"] is False and "typed-wrong-5151" not in t
        st, _ = await call(e, "delete", f"plugins/{kind}1")
        assert st == 200 and f"{kind}1" not in e.store.source_ids()
    finally:
        if kind == "talos":
            assert fake.violations == []
        else:
            await fake.stop()
            assert fake.violations == []


async def test_source_text_with_escape_sequences_reaches_no_widget_raw(dev_tmp):
    """Text from a source is untrusted: an ESC sequence or markup in a device name or check output is drawn as
    printable cells only, in every S2 widget."""
    from tests.plugins.harness import Harness, render, view_of
    from ttywall.plugins.icinga import IcingaPlugin
    from ttywall.plugins.librenms import LibreNMSPlugin
    from ttywall.plugins.unifi import UnifiPlugin
    from ttywall.render.term import LINUX, XTERM

    evil = "\x1b[2J\x1b]0;x\x07<script>alert(1)</script>\r\n\x9b31m"
    nms = FakeLibreNMS()
    await nms.start()
    gw = FakeUnifi()
    await gw.start()
    try:
        nms.device(1)["sysName"] = "core" + evil
        nms.alert(1, "rule" + evil, note=evil)
        h = Harness(LibreNMSPlugin(), {"url": nms.url}, {"token": nms.token})
        snaps = [(LibreNMSPlugin, await h.plugin.poll(h.ctx))]
        await h.sessions.close()
        gw.device("sw1")["state"] = 0
        gw.device("sw1")["name"] = "sw" + evil
        h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": gw.key}, interval=0.02)
        h.start()
        await h.until(lambda: h.snaps)
        snaps.append((UnifiPlugin, h.last))
        await h.stop()
        ic = IcingaPlugin()
        from ttywall.plugins.icinga import Obj

        ic.objs = {"host/x": Obj("x" + evil, None, 1, True, 1.0, evil)}
        ic.cib = {"num_hosts_up": 1, "num_hosts_down": 1, "num_services_ok": 0, "num_services_warning": 0,
                  "num_services_critical": 0, "num_services_unknown": 0}
        snaps.append((IcingaPlugin, ic._snapshot(Harness(IcingaPlugin(), {"url": "https://x", "username": "u"}, {}).ctx)))
    finally:
        await nms.stop()
        await gw.stop()
    for cls, snap in snaps:
        view = view_of(snap)
        shown = ""
        for name, w in cls.widgets.items():
            for prof in (LINUX, XTERM):
                out = render(w({}), view, 80, 24, prof)
                shown += out
                assert not any(ord(c) < 32 and c != "\n" or 0x7f <= ord(c) < 0xa0 for c in out), (cls.name, name)
        assert "<script>" in shown or "[2J" in shown, cls.name  # the text did reach a widget, as text


# ---- pasted kubeconfig / talosconfig (multi-line write-only secrets) -----------------------------------------------

import yaml as _yaml  # noqa: E402

LEAK = "synthetic-leak-token-7788"


def _kc(server: str) -> str:
    return _yaml.safe_dump({
        "current-context": "lab",
        "clusters": [{"name": "lab", "cluster": {"server": server}}, {"name": "o", "cluster": {"server": "https://192.0.2.9"}}],
        "users": [{"name": "reader", "user": {"token": LEAK}}],
        "contexts": [{"name": "lab", "context": {"cluster": "lab", "user": "reader"}},
                     {"name": "o", "context": {"cluster": "o", "user": "reader"}}]})


async def test_kubeconfig_paste_contexts_validate_store_and_never_return(wenv):
    from tests.plugins.fakes.k8s import FakeK8s

    e = wenv
    types = {t["type"]: t for t in json.loads((await call(e, "get", "plugin-types"))[1])["types"]}
    assert types["kubernetes"]["secrets_multiline"] == ["kubeconfig_data"]
    assert types["kubernetes"]["context_secret"] == "kubeconfig_data" and types["icinga"]["context_secret"] == ""
    f = FakeK8s(token=LEAK)
    url = await f.start()
    try:
        text = _kc(url)
        st, b = await call(e, "post", "plugin-types/kubernetes/contexts", {"text": text})
        assert st == 200 and json.loads(b) == {"contexts": ["lab", "o"], "current": "lab"}
        assert LEAK not in b and url not in b
        st, b = await call(e, "post", "plugin-types/icinga/contexts", {"text": text})
        assert st == 404
        st, b = await call(e, "post", "plugin-types/kubernetes/contexts", {"text": "users: [\n " + LEAK})
        assert st == 422 and LEAK not in b
        # a file the plugin cannot use is refused when saving, without quoting it
        bad = _kc(url).replace("token", "exec").replace(LEAK, "x")
        st, b = await call(e, "post", "plugins", {"id": "kc1", "type": "kubernetes", "config": {},
                                                  "secrets": {"kubeconfig_data": bad}})
        assert st == 422 and "exec plugins" in b
        st, b = await call(e, "post", "plugins/kc1/test", {"type": "kubernetes", "config": {"context": "lab"},
                                                           "secrets": {"kubeconfig_data": text}})
        assert json.loads(b)["ok"] is True and "connected" in b and LEAK not in b, b
        st, d = await call(e, "post", "plugins", {"id": "kc1", "type": "kubernetes", "config": {"context": "lab"},
                                                  "secrets": {"kubeconfig_data": text}})
        assert st == 201 and LEAK not in d
        # the stored file's contexts, without pasting again
        st, b = await call(e, "post", "plugin-types/kubernetes/contexts", {"id": "kc1"})
        assert st == 200 and json.loads(b)["contexts"] == ["lab", "o"]
        st, b = await call(e, "post", "plugin-types/kubernetes/contexts", {"id": "nope"})
        assert st == 422
        answers = [d] + [(await call(e, "get", p))[1] for p in ("plugins", "plugins/kc1", "config/export", "config/history", "audit")]
        assert LEAK not in "\n".join(answers) and url not in "\n".join(answers[2:3] + answers[3:4])
        assert f.violations == []
    finally:
        await f.stop()
        await call(e, "delete", "plugins/kc1")


async def test_talosconfig_paste_is_validated_and_never_returned(wenv, dev_tmp):
    e = wenv
    fake = FakeTalos(dev_tmp)
    cfg = {"context": "lab", "contexts": {"lab": {"endpoints": ["192.0.2.11"], "nodes": ["192.0.2.11"], "ca": "synthetic-talosconfig-valid",
                                                  "key": LEAK}, "b": {"endpoints": ["192.0.2.12"]}}}
    text = _yaml.safe_dump(cfg)
    st, b = await call(e, "post", "plugin-types/talos/contexts", {"text": text})
    assert st == 200 and json.loads(b) == {"contexts": ["b", "lab"], "current": "lab"} and LEAK not in b
    st, b = await call(e, "post", "plugins", {"id": "tc1", "type": "talos", "config": {"context": "zzz"},
                                              "secrets": {"talosconfig": text}})
    assert st == 422 and LEAK not in b
    body = {"type": "talos", "config": {"binary": str(fake.script), "context": "lab"}, "secrets": {"talosconfig": text}}
    st, b = await call(e, "post", "plugins/tc1/test", body)
    assert json.loads(b)["ok"] is True and LEAK not in b, b
    st, d = await call(e, "post", "plugins", {"id": "tc1", "type": "talos", "config": body["config"],
                                              "secrets": body["secrets"]})
    assert st == 201 and LEAK not in d
    answers = [(await call(e, "get", p))[1] for p in ("plugins", "plugins/tc1", "config/export", "config/history", "audit")]
    assert LEAK not in "\n".join(answers)
    # another context for the stored file is checked against it, without pasting it again
    st, b = await call(e, "put", "plugins/tc1", {"config": {**body["config"], "context": "zzz"}})
    assert st == 422 and "no context" in b and LEAK not in b
    st, b = await call(e, "put", "plugins/tc1", {"config": {**body["config"], "context": "b"}})
    assert st == 200 and LEAK not in b
    assert fake.violations == []
    await call(e, "delete", "plugins/tc1")
