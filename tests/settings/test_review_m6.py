"""M6 review: wrong key through the real plugin runtime, secrets never stored in clear,
consistent snapshots, no phantom revisions, ownership checks of secrets."""

from __future__ import annotations

import asyncio
import datetime
import threading

import pytest

from ttywall.config import ConfigError, PluginConfig
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.state import Item, Snapshot, SourceState, Store
from ttywall.plugins.base import Plugin, PluginRegistry
from ttywall.settings import LockedError, SettingsStore
from ttywall.settings.process import ProcessSettings, process_settings

SECRET = "clear-text-must-never-land-4242"
KEY_A, KEY_B = "a" * 64, "b" * 64


def open_store(tmp_path, key=KEY_A):
    return SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)), env={"TTYWALL_SECRET_KEY": key})


class NeedsPw(Plugin):
    api = 1
    name = "needspw"
    secrets = {"password": "API password"}

    async def run(self, ctx):
        ctx.secret("password", required=True)
        ctx.publish(Snapshot(items=[Item("x/y", "y", 0)]))
        await asyncio.Event().wait()


class Plain(Plugin):
    api = 1
    name = "plain"

    async def run(self, ctx):
        ctx.publish(Snapshot(items=[Item("a/b", "b", 0)]))
        await asyncio.Event().wait()


def _registry():
    reg = PluginRegistry()
    reg.register(NeedsPw)
    reg.register(Plain)
    return reg


async def test_wrong_master_key_in_the_runtime_is_auth_failed_and_others_run(tmp_path):
    st = open_store(tmp_path, KEY_A)
    st.use_plugin_registry(_registry())
    st.put_object("plugins", "s", {"id": "s", "type": "needspw"})
    st.put_object("plugins", "p", {"id": "p", "type": "plain"})
    st.set_secret("plugins", "s", "password", SECRET)
    st.close()
    st = open_store(tmp_path, KEY_B)  # the key was lost / replaced
    st.use_plugin_registry(_registry())
    cfg = st.snapshot()
    store = Store()

    async def no_sleep(_d):
        await asyncio.Event().wait()

    sched = Scheduler(store, _registry(), RuleSet(()), sleep=no_sleep, secret_factory=cfg.secret_lookup_factory)
    sched.start(cfg.plugins)
    for _ in range(50):
        await asyncio.sleep(0)
    try:
        s = store.view("s").status
        assert s.state is SourceState.AUTH_FAILED and "needs re-entry" in (s.last_error or "")
        assert SECRET not in (s.last_error or "")
        assert store.view("p").status.state is SourceState.FRESH
    finally:
        await sched.stop()
        st.close()


def test_secret_option_in_clear_is_refused_everywhere(tmp_path):
    st = open_store(tmp_path)
    st.use_plugin_registry(_registry())
    with pytest.raises(ConfigError, match="never stored in clear"):
        st.put_object("plugins", "s", {"id": "s", "type": "needspw", "password": SECRET})
    with pytest.raises(ConfigError, match="never stored in clear"):
        st.import_bootstrap({"plugins": [{"id": "s", "type": "needspw", "password": SECRET}]})
    with pytest.raises(ConfigError, match="never stored in clear"):
        st.import_document({"plugins": [{"id": "s", "type": "needspw", "password": SECRET}]})
    st.put_object("plugins", "s", {"id": "s", "type": "needspw", "password_env": "PW"})  # a reference is fine
    st.close()
    blob = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert SECRET.encode() not in blob


async def test_scheduler_refuses_clear_secret_without_echoing_it():
    store = Store()
    sched = Scheduler(store, _registry(), RuleSet(()))
    sched.start([PluginConfig(id="s", type="needspw", raw={"id": "s", "type": "needspw", "password": SECRET})])
    for _ in range(20):
        await asyncio.sleep(0)
    st = store.view("s").status
    await sched.stop()
    assert st.state is SourceState.FAILED and "in clear" in st.last_error and SECRET not in st.last_error


def test_yaml_types_do_not_cause_phantom_revisions(tmp_path):
    st = open_store(tmp_path)
    # a type this store does not know (a plugin directory not loaded here): its options are checked when it runs
    doc = {"plugins": [{"id": "c", "type": "custom", "since": datetime.date(2026, 1, 2), "n": (1, 2)}]}
    assert st.import_bootstrap(doc).changed
    rev = st.revision
    st.close()
    st = open_store(tmp_path)
    assert not st.import_bootstrap(doc).changed and st.revision == rev
    st.close()


def test_secret_owner_checks(tmp_path):
    st = open_store(tmp_path)
    with pytest.raises(ConfigError, match="unknown settings section"):
        st.set_secret("settings", "nonsense", "password", "x")
    with pytest.raises(ConfigError):
        st.set_secret("settings", "mqtt", "bad name!", "x")
    st.set_secret("settings", "mqtt", "password", "x")
    st.set_section("mqtt", {"host": "mqtt.example.com"})
    st.import_document({"general": {"timezone": "UTC"}}, replace=True)
    assert st.get_section("mqtt") is None and st.secret_info() == []  # no orphaned secret


def test_export_placeholder_not_added_next_to_env(tmp_path):
    st = open_store(tmp_path)
    st.set_section("mqtt", {"host": "mqtt.example.com", "password_env": "MQTT_PW"})
    st.set_secret("settings", "mqtt", "password", "x")
    assert "password_file" not in st.export()["mqtt"]


def test_lock_check_is_inside_the_write_transaction(tmp_path):
    """A file import committed between the check and the write must not be overwritten."""
    st = open_store(tmp_path)
    st.put_object("plugins", "a", {"id": "a", "type": "clock"})
    other = open_store(tmp_path)
    other.import_bootstrap({"plugins": [{"id": "a", "type": "clock", "interval": 5}]})
    with pytest.raises(LockedError):
        st.put_object("plugins", "a", {"id": "a", "type": "clock"})
    with pytest.raises(LockedError):
        st.delete_object("plugins", "a")
    other.close()
    st.close()


def test_snapshot_is_consistent_under_a_concurrent_writer(tmp_path):
    st = open_store(tmp_path)
    st.put_object("pages", "p", {"boxes": [{"widget": "a.w", "at": [0, 0, 1, 1]}]})
    st.put_object("plugins", "x", {"id": "x", "type": "clock", "interval": 0})
    with st.db.transaction():
        st.db.execute("UPDATE meta SET value='1000' WHERE key='config_revision'")
    writer = open_store(tmp_path)
    stop = threading.Event()
    errors: list[Exception] = []

    def churn():
        i = 0
        while not stop.is_set():
            i += 1
            try:
                with writer.db.transaction():
                    writer.db.execute("UPDATE meta SET value=? WHERE key='config_revision'", (str(1000 + i),))
                    writer.db.execute("DELETE FROM plugins")
                    writer.db.execute("INSERT INTO plugins (id, json, origin, updated) VALUES ('x', ?, 'ui', 0)",
                                      (f'{{"id":"x","type":"clock","interval":{i}}}',))
            except Exception as e:  # noqa: BLE001
                errors.append(e)

    t = threading.Thread(target=churn)
    t.start()
    try:
        for _ in range(200):
            cfg = st.snapshot()
            assert [p.id for p in cfg.plugins] == ["x"]
            assert cfg.revision == 1000 + int(cfg.plugins[0].raw["interval"])
    finally:
        stop.set()
        t.join()
        writer.close()
        st.close()
    assert not errors


def test_process_settings_for_later_milestones():
    env = {"TTYWALL_TRUSTED_PROXIES": "198.51.100.0/24, 203.0.113.7/32", "TTYWALL_ADMIN_PASSWORD": SECRET,
           "TTYWALL_HTTPS_LISTEN": "", "TTYWALL_HA_MODE": "False"}
    ps = process_settings({"server": {"https": {"listen": "0.0.0.0:9443"}}}, None, env=env, data_dir_flag="/x")
    assert ps.trusted_proxies == ("198.51.100.0/24", "203.0.113.7/32")
    assert ps.https_listen == "" and ps.ha_mode == "false" and ps.admin_password == SECRET
    assert SECRET not in repr(ps)
    ps = process_settings({"server": {"https": {"listen": "0.0.0.0:9443"}, "trusted_proxies": ["192.0.2.0/24"]}},
                          None, env={}, data_dir_flag="/x")
    assert ps.https_listen == "0.0.0.0:9443" and ps.trusted_proxies == ("192.0.2.0/24",)


def test_corrupt_database_is_a_clear_error_and_exit_2(tmp_path, capsys, monkeypatch):
    from ttywall import app
    from ttywall.settings import StoreUnusable

    monkeypatch.setenv("TTYWALL_SECRET_KEY", KEY_A)
    (tmp_path / "ttywall.db").write_bytes(b"\x00garbage" * 600)
    with pytest.raises(StoreUnusable):
        open_store(tmp_path)
    assert app.main(["--data-dir", str(tmp_path)]) == 2
    assert "unusable" in capsys.readouterr().err


def test_mqtt_username_and_password_from_the_store(tmp_path):
    from ttywall.control.mqtt import resolve_credentials

    st = open_store(tmp_path)
    st.set_section("mqtt", {"host": "mqtt.example.com"})
    st.set_secret("settings", "mqtt", "username", "u1")
    st.set_secret("settings", "mqtt", "password", "p1")
    look = st.snapshot().secret_lookup("settings", "mqtt")
    assert resolve_credentials({"host": "h"}, look) == ("u1", "p1")
    assert resolve_credentials({"host": "h", "username": "lit"}, look) == ("lit", "p1")
    st.close()
    st = open_store(tmp_path, KEY_B)  # wrong key: connect without credentials, no crash
    assert resolve_credentials({"host": "h"}, st.snapshot().secret_lookup("settings", "mqtt")) == (None, None)


def test_master_key_in_standard_base64_decodes_without_a_warning():
    # `openssl rand -base64 32` (README) gives '+' and '/': decoded as standard base64, no FutureWarning from the
    # URL-safe decoder, and the same 32 bytes as the URL-safe spelling of the key
    import base64
    import warnings

    from ttywall.settings.secrets import _parse_key

    raw = bytes(range(200, 232))  # encodes with '+' and '/'
    std = base64.b64encode(raw).decode()
    assert "+" in std or "/" in std
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _parse_key(std) == raw
        assert _parse_key(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw
