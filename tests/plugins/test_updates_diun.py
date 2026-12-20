"""updates plugin, backend diun: Diun's MQTT notifications against a fake broker (synthetic data only)."""

from __future__ import annotations

import json

import jsonschema
import pytest

from tests.plugins.fakes.mqtt import FakeMqtt
from tests.plugins.harness import Harness, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins.base import inherit_server_mqtt, inherits_server_mqtt, validate_options
from ttywall.plugins.updates import DiunPending, ListWidget, UpdatesPlugin, parse_diun, split_image

NOW = 1_800_000_000.0
DAY = 86400.0


def note(image="docker.io/example/web:1.3.0", status="new", digest="sha256:aaaaaaaaaaaaaaaaaaaa", **kw):
    return json.dumps({"diun_version": "4.28.0", "hostname": "node1", "status": status, "provider": "docker", "image": image,
                       "hub_link": "https://hub.docker.com/r/example/web", "mime_type": "application/vnd.oci.image.index.v1+json",
                       "digest": digest, "created": "2026-12-01T10:00:00Z", "platform": "linux/amd64", **kw})


@pytest.fixture
async def broker():
    b = FakeMqtt()
    await b.start()
    yield b
    await b.stop()


class Clock:
    t = NOW

    def __call__(self):
        return self.t


def mk(b, clock=None, state=None, **cfg):
    h = Harness(UpdatesPlugin(now=clock or Clock()), {"backend": "diun", "host": b.host, "port": b.port, "timeout": 2, **cfg}, interval=2.0)
    if state is not None:
        h.ctx.save_state(state)
    return h


def keys(h):
    return {i.key: i for i in h.last.items}


def test_schema_and_options():
    jsonschema.Draft202012Validator.check_schema(UpdatesPlugin.config_schema)
    validate_options(UpdatesPlugin, {"id": "u", "type": "updates", "backend": "diun"})
    validate_options(UpdatesPlugin, {"id": "u", "type": "updates", "backend": "diun", "topic": "docker/diun", "max_age_days": 7,
                                     "host": "mqtt.example.net", "tls": True, "username": "ttywall", "password_env": "X"})
    assert UpdatesPlugin.check_config({"backend": "diun"}) is None
    assert UpdatesPlugin.check_config({"backend": "diun", "topic": "a/#/b"}) == (["topic"], "bad-topic")
    with pytest.raises(jsonschema.ValidationError):
        validate_options(UpdatesPlugin, {"id": "u", "type": "updates", "backend": "diun", "max_age_days": -1})


def test_server_broker_is_inherited_for_diun_only():
    mqtt = {"host": "mqtt.example.net", "port": 1883, "username": "ttywall"}
    assert inherits_server_mqtt(UpdatesPlugin, {"backend": "diun"})
    assert not inherits_server_mqtt(UpdatesPlugin, {"backend": "wud"}) and not inherits_server_mqtt(UpdatesPlugin, {})
    assert not inherits_server_mqtt(UpdatesPlugin, {"backend": "diun", "host": "other.example.net"})
    raw, _ = inherit_server_mqtt(UpdatesPlugin, {"backend": "diun"}, None, (mqtt, lambda c, n: "pw"))
    assert raw["host"] == "mqtt.example.net" and raw["username"] == "ttywall"
    same, _ = inherit_server_mqtt(UpdatesPlugin, {"backend": "wud", "url": "http://wud.example.net"}, None, (mqtt, None))
    assert "host" not in same


def test_parse_and_image_names():
    assert split_image("docker.io/library/nginx:1.27@sha256:abc") == ("nginx", "1.27")
    assert split_image("ghcr.io/example/app") == ("ghcr.io/example/app", "latest")
    assert split_image("registry.example.net:5000/app:2") == ("registry.example.net:5000/app", "2")
    n = parse_diun(note().encode(), NOW)
    assert n and n["repo"] == "example/web" and n["tag"] == "1.3.0" and n["host"] == "node1" and n["status"] == "new"
    for bad in (b"", b"not json", b"[]", b'{"image": ""}', b'{"status": "new"}', b'{"image": 5}', b"x" * 70000):
        assert parse_diun(bad, NOW) is None
    esc = parse_diun(json.dumps({"image": "ex/app:1\x1b[2J", "hostname": "n\x07"}).encode(), NOW)
    assert esc and "\x1b" not in esc["tag"] + esc["host"] and "\x07" not in esc["host"]


def test_pending_rules():
    p = DiunPending()
    add = lambda payload, t=NOW: p.add(parse_diun(payload.encode(), t))   # noqa: E731
    assert add(note("example/web:1.3.0", "new"))
    assert add(note("example/web:1.4.0", "new"), NOW + 5)           # a newer tag replaces the older new one
    assert [e["tag"] for e in p.entries.values()] == ["1.4.0"]
    assert add(note("example/db:latest", "update", "sha256:1111111111111111"))
    assert not add(note("example/db:latest", "update", "sha256:1111111111111111"), NOW + 9)   # same news: first seen kept
    assert p.entries["node1/example/db@linux/amd64:latest"]["seen"] == NOW
    assert add(note("example/db:latest", "update", "sha256:2222222222222222"), NOW + 10)
    assert len(p.entries) == 2
    assert add(note("example/db:latest", "unchange"))               # cleared (Diun's status)
    assert not add(note("example/db:latest", "unchanged"))
    assert not add(note("example/web:1.3.0", "unchanged"))          # a different tag: nothing to clear
    assert add(note("example/web:1.4.0", "unchanged")) and not p.entries
    assert not add(note("example/web:1.4.0", "weird"))
    add(note("example/web:1.4.0", "new"))
    assert not p.expire(NOW + 10 * DAY, 0) and not p.expire(NOW + 10 * DAY, 30 * DAY)
    assert p.expire(NOW + 31 * DAY, 30 * DAY) and not p.entries


def test_pending_is_bounded_and_load_is_tolerant():
    p = DiunPending()
    for n in range(250):
        p.add(parse_diun(note(f"example/app{n}:1", "new").encode(), NOW))
    assert len(p.entries) == 200 and "node1/example/app0@linux/amd64" not in p.entries
    assert len(json.dumps(p.dump())) < 64 * 1024
    for junk in (None, 5, {}, {"v": 2, "pending": {}}, {"v": 1, "pending": {"a": 5, "b": {"repo": 3}}}):
        assert DiunPending.load(junk).entries == {}
    assert DiunPending.load({"v": 1, "pending": {"a": {"repo": "x/y"}}}).entries["a"]["tag"] == "latest"


def test_saved_state_fits_the_store_limit():
    p = DiunPending()
    for n in range(200):   # long names: 200 entries would be well over the 64 KiB a saved state may have
        p.add(parse_diun(note(f"registry.example.net/{'g' * 80}/app{n}:{'t' * 50}", "update", "sha256:" + "f" * 64,
                              hostname="h" * 60).encode(), NOW))
    assert len(p.entries) == 200
    doc = p.dump()
    assert len(json.dumps(doc, sort_keys=True)) <= 60 * 1024 and 0 < len(doc["pending"]) < 200
    assert "app199" in json.dumps(doc) and "app0:" not in json.dumps(doc)     # the newest are kept


async def test_notifications_become_rows_and_clear(broker):
    h = mk(broker)
    h.start()
    try:
        await h.until(lambda: h.snaps and len(broker.subs) == 1)
        assert h.last.items == () and h.last.facts["updates"] == 0
        await broker.publish("docker/diun", note())
        await h.until(lambda: len(h.last.items) == 1)
        it = next(iter(keys(h).values()))
        assert it.severity is Severity.INFO and it.title.startswith("example/web") and it.labels["latest"] == "1.3.0"
        assert it.labels["update"] == "1" and it.labels["kind"] == "update" and "new tag 1.3.0" in it.detail
        await broker.publish("docker/diun", note("example/db:15", "update", "sha256:abcdef0123456789"))
        await broker.publish("other/topic", note("example/ignored:1"))          # outside the filter
        await broker.publish("docker/diun", "garbage")
        await h.until(lambda: len(h.last.items) == 2)
        assert {i.labels["latest"] for i in h.last.items} == {"1.3.0", "15@abcdef01"}
        assert h.last.facts["updates"] == 2
        await broker.publish("docker/diun", note("example/db:15", "unchanged"))
        await h.until(lambda: len(h.last.items) == 1)
        assert broker.violations == [] and 3 not in broker.packets          # never a PUBLISH
    finally:
        await h.stop()


async def test_pending_survives_a_restart_and_ages_out(broker):
    clock = Clock()
    h = mk(broker, clock)
    h.start()
    try:
        await h.until(lambda: h.snaps and len(broker.subs) == 1)
        await broker.publish("docker/diun", note())
        await h.until(lambda: len(h.last.items) == 1)
        await h.until(lambda: h.ctx.load_state() is not None)
        state = h.ctx.load_state()
    finally:
        await h.stop()
    clock.t = NOW + 40 * DAY
    h2 = mk(broker, clock, state=state, max_age_days=90)      # a restart: the first snapshot is from the state
    h2.start()
    try:
        await h2.until(lambda: h2.snaps)
        it = h2.last.items[0]
        assert it.severity is Severity.WARN and "reported 40 days ago" in it.detail and it.labels["age"] == "40"
    finally:
        await h2.stop()
    clock.t = NOW + 100 * DAY
    h3 = mk(broker, clock, state=state, max_age_days=90)
    h3.start()
    try:
        await h3.until(lambda: h3.snaps)
        assert h3.last.items == ()
    finally:
        await h3.stop()


async def test_login_wrong_filter_and_test_method(broker):
    h = mk(broker, topic="docker/#")
    h.start()
    try:
        await h.until(lambda: h.snaps and len(broker.subs) == 1)
        await broker.publish("docker/diun", note())
        await broker.publish("docker/diun", note())
        await h.until(lambda: len(h.last.items) == 1)
    finally:
        await h.stop()
    h = mk(broker)
    try:
        assert "subscribed to docker/diun" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()
    h = mk(broker, host="")
    try:
        with pytest.raises(ValueError, match="no broker"):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


def test_widget_says_up_to_date_with_no_pending():
    from ttywall.core.state import Snapshot
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX

    snap = Snapshot(facts={"updates": 0, "checked": 0, "oldest_days": 0})
    assert "up to date" in render(ListWidget(), view_of(snap), 40, 4, LINUX)
