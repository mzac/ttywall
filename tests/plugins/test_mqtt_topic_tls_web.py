"""mqtt_topic: TLS (ca_file / verify), the web Test button without a host, and the reconnect when the server's MQTT
settings change (apply_config). Synthetic data; the brokers are fakes on ephemeral local ports."""
from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess

import pytest

from tests.plugins.fakes.mqtt import FakeMqtt
from tests.plugins.harness import Harness
from tests.web.conftest import env  # noqa: F401  (fixture)
from tests.plugins.s2_helpers import wait_for
from ttywall.plugins._mqtt import MqttError
from ttywall.plugins.mqtt_topic import MqttTopicPlugin


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    """A throwaway self-signed certificate for 127.0.0.1 (it is its own CA)."""
    if not shutil.which("openssl"):
        pytest.skip("openssl not available")
    d = tmp_path_factory.mktemp("tls")
    crt, key = d / "ca.pem", d / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=broker.example.net",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(crt)],
                   check=True, capture_output=True)
    return crt, key


@pytest.fixture
async def tls_broker(cert):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert[0], cert[1])
    b = FakeMqtt()
    await b.start(tls=ctx)
    yield b
    await b.stop()


def mk(b, **config):
    cfg = {"host": b.host, "port": b.port, "timeout": 2, "tls": True, "topics": ["t/#"], **config}
    return Harness(MqttTopicPlugin(), cfg, {}, interval=2.0)


async def _reads(b, **config) -> bool:
    await b.publish("t/a", "1", retain=True)
    h = mk(b, **config)
    h.start()
    try:
        await h.until(lambda: bool(h.snaps), timeout=6)
        return "topic/t/a" in {i.key for i in h.last.items}
    finally:
        await h.stop()


async def test_tls_with_ca_file(tls_broker, cert):
    assert await _reads(tls_broker, ca_file=str(cert[0]))
    assert tls_broker.violations == []


async def test_tls_verify_false_needs_no_ca(tls_broker):
    assert await _reads(tls_broker, verify=False)


async def test_tls_unknown_ca_is_refused(tls_broker):
    h = mk(tls_broker)         # system trust store only: the throwaway certificate is not in it
    with pytest.raises(MqttError, match="not trusted"):
        await MqttTopicPlugin().test(h.ctx)
    await h.sessions.close()


async def test_tls_test_method(tls_broker, cert):
    await tls_broker.publish("t/a", "1", retain=True)
    h = mk(tls_broker, ca_file=str(cert[0]))
    msg = await MqttTopicPlugin().test(h.ctx)
    await h.sessions.close()
    assert "connected to 127.0.0.1" in msg and "1 topic" in msg


# ---- the web Test button and the broker change ---------------------------------------------------------------------


@pytest.fixture
async def wenv(env):
    from tests.web.test_m10 import wire

    sch, sess = await wire(env)
    yield env
    await sch.stop()
    await sess.close()


async def _post(env, path, body):
    r = await env.client.post("/api/v1/" + path, json=body, headers=env.hdr())
    return r.status, await r.json()


async def _put(env, path, body):
    r = await env.client.put("/api/v1/" + path, json=body, headers=env.hdr())
    return r.status, await r.json()


async def test_test_button_without_host_uses_the_server_broker(wenv):
    e = wenv
    b = FakeMqtt()
    await b.start()
    try:
        await b.publish("srv/x", "5", retain=True)
        src = {"type": "mqtt_topic", "config": {"topics": ["srv/#"], "timeout": 2}}
        # no MQTT settings yet: the source says so
        st, t = await _post(e, "plugins/none/test", src)
        assert st == 200 and t["ok"] is False and "no broker" in t["message"], t
        st, d = await _put(e, "settings/mqtt", {"settings": {"host": b.host, "port": b.port}})
        assert st == 200, d
        st, t = await _post(e, "plugins/none/test", src)
        assert t["ok"] is True and f"connected to {b.host}:{b.port}" in t["message"] and "1 topic" in t["message"], t
        assert b.violations == []
        # a stored source without a host works the same
        st, d = await _post(e, "plugins", {"id": "mq1", "type": "mqtt_topic", "config": src["config"]})
        assert st == 201, d
        st, t = await _post(e, "plugins/mq1/test", {})
        assert t["ok"] is True and "1 topic" in t["message"], t
        # an instance with its own host never gets the server's broker
        other = FakeMqtt()
        await other.start()
        try:
            st, t = await _post(e, "plugins/none/test", {"type": "mqtt_topic", "config": {
                **src["config"], "host": other.host, "port": other.port}})
            assert t["ok"] is True and f":{other.port}" in t["message"] and other.logins
        finally:
            await other.stop()
    finally:
        await b.stop()


async def test_apply_config_reconnects_when_the_broker_changes(wenv):
    from tests.plugins.s2_helpers import wait_state
    from ttywall.core.state import SourceState

    e = wenv
    b1, b2 = FakeMqtt(), FakeMqtt()
    await b1.start()
    await b2.start()
    try:
        await b1.publish("srv/x", "1", retain=True)
        await b2.publish("srv/y", "2", retain=True)
        assert (await _put(e, "settings/mqtt", {"settings": {"host": b1.host, "port": b1.port}}))[0] == 200
        st, d = await _post(e, "plugins", {"id": "mq1", "type": "mqtt_topic", "config": {"topics": ["srv/#"], "timeout": 2}})
        assert st == 201, d
        await wait_state(e.store, "mq1", SourceState.FRESH)
        await wait_for(lambda: [i.key for i in e.store.view("mq1").items] == ["topic/srv/x"])
        # the broker changes in Settings > MQTT: the source is restarted and reads from the new one
        assert (await _put(e, "settings/mqtt", {"settings": {"host": b2.host, "port": b2.port}}))[0] == 200
        await wait_for(lambda: [i.key for i in e.store.view("mq1").items] == ["topic/srv/y"])
        assert b2.violations == [] and b1.violations == []
        # saving the same broker again does not restart the source (same task) nor reconnect
        sch = next(x for x in e.extra if hasattr(x, "restart_server_mqtt_users"))
        task, n = sch._instances["mq1"].task, len(b2.logins)
        assert (await _put(e, "settings/mqtt", {"settings": {"host": b2.host, "port": b2.port}}))[0] == 200
        await e.ctx.reapply("t")
        await asyncio.sleep(0.3)
        assert sch._instances["mq1"].task is task and len(b2.logins) == n
    finally:
        await b1.stop()
        await b2.stop()
