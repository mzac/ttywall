"""M6 acceptance: settings store, origins, bootstrap import, secrets, snapshot, state import."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
import yaml

from ttywall.config import ConfigError, build_config, load_config
from ttywall.settings import (Database, LockedError, MasterKeyError, NeedsReentry, SchemaTooNew, SecretBox,
                              SettingsStore)
from ttywall.settings.db import SCHEMA_VERSION
from ttywall.settings.process import ProcessSettings

ROOT = Path(__file__).resolve().parents[2]
SECRET = "hunter2-very-secret-value-4711"
KEY_A = "a" * 64
KEY_B = "b" * 64


def open_store(tmp_path, key=KEY_A, **kw) -> SettingsStore:
    env = {"TTYWALL_SECRET_KEY": key} if key else {}
    return SettingsStore.open(ProcessSettings(data_dir=str(tmp_path), **kw), env=env)


PLUGIN = {"id": "icinga", "type": "icinga", "url": "https://icinga.example.com:5665", "username": "ttywall"}


# ---- schema and migrations ------------------------------------------------------------------


def test_schema_created_and_versioned(tmp_path):
    st = open_store(tmp_path)
    assert st.db.version == SCHEMA_VERSION == 3
    tables = {r["name"] for r in st.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("meta", "settings", "plugins", "pages", "dashboards", "themes", "schedules", "secrets", "displays",
              "pairing", "users", "identities", "sessions", "api_tokens", "viewer_keys", "runtime", "history", "audit"):
        assert t in tables
    st.close()
    assert (tmp_path / "ttywall.db").exists()
    assert oct((tmp_path / "ttywall.db").stat().st_mode & 0o777) == "0o600"


def test_newer_database_refuses_to_start(tmp_path):
    open_store(tmp_path).close()
    c = sqlite3.connect(tmp_path / "ttywall.db")
    c.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    c.commit()
    c.close()
    with pytest.raises(SchemaTooNew, match="newer ttywall"):
        open_store(tmp_path)


def test_reopen_keeps_instance_id(tmp_path):
    a = open_store(tmp_path)
    iid = a.meta("instance_id")
    a.close()
    assert open_store(tmp_path).meta("instance_id") == iid


# ---- objects, origins, locking ------------------------------------------------------------------


def test_ui_object_survives_restart(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "icinga", PLUGIN)
    st.set_section("problems", {"ack_ttl": "12h"})
    st.close()
    st = open_store(tmp_path)
    o = st.get_object("plugins", "icinga")
    assert o.origin == "ui" and o.doc == PLUGIN
    cfg = st.snapshot()
    assert [p.id for p in cfg.plugins] == ["icinga"]
    assert cfg.problems.ack_ttl == 12 * 3600


def test_invalid_change_rejected_and_nothing_written(tmp_path):
    st = open_store(tmp_path)
    rev = st.revision
    with pytest.raises(ConfigError):
        st.put_object("plugins", "x", {"id": "x"})  # no type
    with pytest.raises(ConfigError):
        st.set_section("mqtt", {"port": 1})  # no host
    with pytest.raises(ConfigError):  # cross-object: display names an unknown page
        st.put_object("display_configs", "d", {"pages": ["nope"]})
    assert st.list_objects("plugins") == [] and st.list_objects("display_configs") == []
    assert st.revision == rev


def test_file_declared_object_wins_and_is_locked(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "icinga", {**PLUGIN, "url": "https://ui.example.com"})
    rep = st.import_bootstrap({"plugins": [PLUGIN]})
    assert "plugins/icinga" in rep.overridden
    o = st.get_object("plugins", "icinga")
    assert o.origin == "file" and o.locked and o.doc["url"] == PLUGIN["url"]
    with pytest.raises(LockedError):
        st.put_object("plugins", "icinga", {**PLUGIN, "url": "https://x.example.com"})
    with pytest.raises(LockedError):
        st.delete_object("plugins", "icinga")
    st.close()
    st = open_store(tmp_path)  # still locked after restart
    assert st.get_object("plugins", "icinga").locked


def test_removing_from_file_removes_object_but_not_ui_objects(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "mine", {"id": "mine", "type": "clock"})
    st.import_bootstrap({"plugins": [PLUGIN, {"id": "clk", "type": "clock"}], "mqtt": {"host": "mqtt.example.com"},
                         "pages": {"p": {}}})
    st.set_secret("plugins", "icinga", "password", SECRET)
    rep = st.import_bootstrap({"plugins": [{"id": "clk", "type": "clock"}]})
    assert sorted(rep.removed) == ["pages/p", "plugins/icinga", "section mqtt"]
    assert {o.id for o in st.list_objects("plugins")} == {"mine", "clk"}
    assert st.get_section("mqtt") is None and st.get_object("pages", "p") is None
    assert st.secret_info() == []  # the removed object's secrets went with it
    assert st.get_object("plugins", "mine").origin == "ui"


def test_import_is_idempotent_and_order_preserved(tmp_path):
    st = open_store(tmp_path)
    doc = {"plugins": [{"id": "b", "type": "clock"}, {"id": "a", "type": "clock"}]}
    assert st.import_bootstrap(doc).changed
    rev = st.revision
    assert not st.import_bootstrap(doc).changed and st.revision == rev
    assert [p.id for p in st.snapshot().plugins] == ["b", "a"]


def test_bad_bootstrap_changes_nothing(tmp_path):
    st = open_store(tmp_path)
    st.import_bootstrap({"plugins": [{"id": "a", "type": "clock"}]})
    with pytest.raises(ConfigError):
        st.import_bootstrap({"plugins": [{"id": "a", "type": "clock"}, {"id": "a", "type": "clock"}]})
    with pytest.raises(ConfigError):
        st.import_bootstrap({"bogus": 1})
    assert [o.id for o in st.list_objects("plugins")] == ["a"]


def test_import_document_skips_locked_and_replace(tmp_path):
    st = open_store(tmp_path)
    st.import_bootstrap({"plugins": [PLUGIN]})
    st.put_object("pages", "old", {})
    rep = st.import_document({"plugins": [{**PLUGIN, "url": "https://evil.example.com"}, {"id": "n", "type": "clock"}]},
                             replace=True)
    assert rep.skipped == ["plugins/icinga"] and "plugins/n" in rep.added and "pages/old" in rep.removed
    assert st.get_object("plugins", "icinga").doc["url"] == PLUGIN["url"]


def test_history_keeps_last_20_and_no_secrets(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "p", {"id": "p", "type": "clock"})
    st.set_secret("plugins", "p", "token", SECRET)
    for i in range(25):
        st.set_section("problems", {"ack_ttl": f"{i + 1}h"})
    h = st.history(100)
    assert len(h) == 20 and h[0]["revision"] == st.revision
    blob = json.dumps([dict(r) for r in st.db.query("SELECT * FROM history")])
    assert SECRET not in blob


# ---- snapshot --------------------------------------------------------------------------------


def _cfg_view(c):
    return (c.ssh_host, c.ssh_port, c.http_host, c.http_port, c.timezone, c.theme, c.max_viewers, c.plugin_dirs,
            c.displays, c.mqtt, c.problems, [(p.id, p.type, dict(p.raw)) for p in c.plugins], c.rules, dict(c.pages))


def test_example_config_snapshot_identical_to_direct_load(tmp_path):
    from ttywall.settings.process import process_settings, read_bootstrap

    path = ROOT / "examples" / "config.example.yaml"
    data = read_bootstrap(path)
    proc = process_settings(data, str(path), data_dir_flag=str(tmp_path))
    st = SettingsStore.open(proc, env={"TTYWALL_SECRET_KEY": KEY_A})
    st.import_bootstrap(data)
    snap = st.snapshot()
    direct = load_config(path)
    assert _cfg_view(snap) == _cfg_view(direct)
    assert snap.page_names_for("desk-1") == direct.page_names_for("desk-1")


def test_golden_frames_identical_via_store(tmp_path):
    """Render the example config's pages from the store snapshot and from the file: same cells."""
    from tests.render.test_layout import FakeClock, T0, info, mk_store  # reuse the golden fixture
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX
    from ttywall.settings.process import process_settings, read_bootstrap

    path = ROOT / "examples" / "config.example.yaml"
    data = read_bootstrap(path)
    st = SettingsStore.open(process_settings(data, str(path), data_dir_flag=str(tmp_path)),
                            env={"TTYWALL_SECRET_KEY": KEY_A})
    st.import_bootstrap(data)
    dumps = []
    for cfg in (st.snapshot(), load_config(path)):
        s = mk_store(FakeClock(T0))
        s.pages = cfg.pages
        for name in cfg.pages:
            g = render_page(s, name, 160, 45, LINUX, 0, info(now=s.clock(), page_name=name))
            dumps.append((name, "\n".join(g.text_lines()), bytes(g.fg), bytes(g.bg)))
    half = len(dumps) // 2
    assert dumps[:half] == dumps[half:]


def test_disabled_objects_are_not_in_snapshot(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "a", {"id": "a", "type": "clock"}, enabled=False)
    assert st.snapshot().plugins == []


# ---- secrets ---------------------------------------------------------------------------------


def _all_bytes(d: Path) -> bytes:
    return b"".join(p.read_bytes() for p in d.iterdir() if p.is_file() and p.name != "secret.key")


def test_secret_not_in_database_files_export_or_info(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "icinga", PLUGIN)
    st.set_secret("plugins", "icinga", "password", SECRET)
    st.set_section("mqtt", {"host": "mqtt.example.com"})
    st.set_secret("settings", "mqtt", "password", SECRET + "-mqtt")
    assert st.get_secret("plugins", "icinga", "password") == SECRET
    # `strings` on every file of the data directory, while open (WAL present) and after close
    for phase in ("open", "closed"):
        blob = _all_bytes(tmp_path)
        assert SECRET.encode() not in blob and SECRET.encode()[::-1] not in blob
        if phase == "open":
            st.close()
    st = open_store(tmp_path)
    out = yaml.safe_dump(st.export())
    assert SECRET not in out and "password_file: /secrets/icinga/password" in out
    assert SECRET not in json.dumps(st.secret_info()) and SECRET not in repr(st.snapshot())
    assert st.secret_info("plugins", "icinga")[0] == {
        "kind": "plugins", "owner": "icinga", "name": "password", "set": True,
        "updated": st.secret_info("plugins", "icinga")[0]["updated"], "needs_reentry": False}


def test_wrong_master_key_means_needs_reentry_not_a_crash(tmp_path):
    st = open_store(tmp_path, KEY_A)
    st.put_object("plugins", "icinga", PLUGIN)
    st.set_secret("plugins", "icinga", "password", SECRET)
    st.close()
    st = open_store(tmp_path, KEY_B)
    with pytest.raises(NeedsReentry) as ei:
        st.get_secret("plugins", "icinga", "password")
    assert SECRET not in str(ei.value)
    assert st.secret_info()[0]["needs_reentry"] is True
    st.snapshot()  # everything else works
    # the plugin runtime turns it into AuthError
    from ttywall.plugins.base import AuthError, Context

    ctx = Context("icinga", PLUGIN, publish=lambda s: None, set_status=lambda *a: None,
                  secret_lookup=st.secret_lookup("plugins", "icinga"))
    with pytest.raises(AuthError, match="needs re-entry"):
        ctx.secret("password")
    # re-entering with the new key fixes it
    st.set_secret("plugins", "icinga", "password", "new-value-123")
    assert ctx.secret("password") == "new-value-123"


def test_ciphertext_bound_to_owner_and_field():
    box = SecretBox.from_key_text(KEY_A)
    nonce, ct = box.encrypt("plugins", "a", "password", "v")
    assert box.decrypt("plugins", "a", "password", nonce, ct) == "v"
    for args in (("plugins", "b", "password"), ("plugins", "a", "token"), ("pages", "a", "password")):
        with pytest.raises(NeedsReentry):
            box.decrypt(*args, nonce, ct)
    n2, ct2 = box.encrypt("plugins", "a", "password", "v")
    assert n2 != nonce and ct2 != ct  # random nonce


def test_master_key_sources(tmp_path):
    env = {}
    b1 = SecretBox.load(tmp_path / "d1", env)  # generated
    kf = tmp_path / "d1" / "secret.key"
    assert kf.exists() and oct(kf.stat().st_mode & 0o777) == "0o600" and b1.source == "generated"
    assert SecretBox.load(tmp_path / "d1", env).key_id == b1.key_id  # stable
    ext = tmp_path / "ext.key"
    ext.write_text("my passphrase\n")
    b2 = SecretBox.load(tmp_path / "d1", {"TTYWALL_SECRET_KEY_FILE": str(ext)})
    assert b2.key_id != b1.key_id and b2.source == "file"
    assert SecretBox.load(None, {"TTYWALL_SECRET_KEY": KEY_A}).key_id == SecretBox.from_key_text(KEY_A).key_id
    with pytest.raises(MasterKeyError):
        SecretBox.load(None, {"TTYWALL_SECRET_KEY_FILE": str(tmp_path / "missing")})


def test_secret_lookup_file_wins_then_store(tmp_path, monkeypatch):
    st = open_store(tmp_path)
    st.put_object("plugins", "icinga", PLUGIN)
    look = st.secret_lookup("plugins", "icinga")
    assert look(PLUGIN, "password") is None
    st.set_secret("plugins", "icinga", "password", "stored")
    assert look(PLUGIN, "password") == "stored"
    f = tmp_path / "pw"
    f.write_text("from-file\n")
    assert look({**PLUGIN, "password_file": str(f)}, "password") == "from-file"
    monkeypatch.setenv("PW_ENV", "from-env")
    assert look({**PLUGIN, "password_env": "PW_ENV"}, "password") == "from-env"


def test_secret_change_restarts_plugin_instance(tmp_path):
    st = open_store(tmp_path)
    st.put_object("plugins", "icinga", PLUGIN)
    a = st.snapshot().plugins[0]
    st.set_secret("plugins", "icinga", "password", "x1")
    b = st.snapshot().plugins[0]
    assert a.raw == b.raw and a.secret_rev != b.secret_rev


def test_rekey(tmp_path):
    st = open_store(tmp_path, KEY_A)
    st.put_object("plugins", "icinga", PLUGIN)
    st.set_secret("plugins", "icinga", "password", SECRET)
    st.rekey(SecretBox.from_key_text(KEY_B))
    st.close()
    st = open_store(tmp_path, KEY_B)
    assert st.get_secret("plugins", "icinga", "password") == SECRET


def test_secret_requires_owner_and_value(tmp_path):
    st = open_store(tmp_path)
    with pytest.raises(KeyError):
        st.set_secret("plugins", "nope", "password", "x")
    with pytest.raises(ConfigError):
        st.set_secret("settings", "mqtt", "password", "")


# ---- runtime state ---------------------------------------------------------------------------


def test_state_json_imported_once(tmp_path):
    state = {"version": 1, "acks": {"k8s/pod/x": {"source": "k8s", "severity": 3, "at": 100.0}},
             "mute": None, "displays": {"desk-1": {"page": 1, "screen": "on"}}}
    (tmp_path / "state.json").write_text(json.dumps(state))
    st = open_store(tmp_path)
    assert st.import_state_json(tmp_path / "state.json") is True
    assert not (tmp_path / "state.json").exists() and (tmp_path / "state.json.imported").exists()
    from ttywall.core.state import Store

    s = Store(runtime=st)
    assert "k8s/pod/x" in s._acks and s._display["desk-1"]["page"] == 1
    st.close()
    # a restored old file is not imported a second time
    (tmp_path / "state.json").write_text(json.dumps({"version": 1, "acks": {}, "displays": {}}))
    st = open_store(tmp_path)
    assert st.import_state_json(tmp_path / "state.json") is False
    assert "k8s/pod/x" in Store(runtime=st)._acks


def test_runtime_roundtrip_through_store(tmp_path, clock):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot, Store

    st = open_store(tmp_path)
    s = Store(clock=clock, runtime=st)
    s.register_source("k8s", 30)
    s.publish("k8s", Snapshot(items=[Item("pod/a", "pod a", Severity.CRIT)]))
    s.tick()
    s.ack_all()
    s.mute(15)
    s.set_display_state("desk-1", page="net", screen=False)
    st.close()
    s2 = Store(clock=clock, runtime=open_store(tmp_path))
    s2.register_source("k8s", 30)
    s2.publish("k8s", Snapshot(items=[Item("pod/a", "pod a", Severity.CRIT)]))
    assert s2.is_muted and s2.display_state("desk-1") == {"page": "net", "screen": False}
    assert s2.problems()[0].acked


def test_unreadable_state_json_not_imported(tmp_path):
    (tmp_path / "state.json").write_text("{not json")
    st = open_store(tmp_path)
    assert st.import_state_json(tmp_path / "state.json") is False
    assert (tmp_path / "state.json").exists()


def test_in_memory_store_works():
    st = SettingsStore.open(ProcessSettings(data_dir=None), env={})
    st.put_object("plugins", "a", {"id": "a", "type": "clock"})
    assert st.snapshot().plugins[0].id == "a"


def test_integrity_check_names_newest_backup(tmp_path):
    import pytest
    from ttywall.settings.db import Database, StoreUnusable
    (tmp_path / "backups").mkdir()
    for n in ("ttywall-backup-20260101T000000Z.zip", "ttywall-backup-20260301T000000Z.zip"):
        (tmp_path / "backups" / n).write_bytes(b"x")
    db = Database(tmp_path / "ttywall.db")
    db.close()
    raw = bytearray((tmp_path / "ttywall.db").read_bytes())
    for i in range(4096, len(raw)):
        raw[i] = 0xAB
    (tmp_path / "ttywall.db").write_bytes(bytes(raw))
    for ext in ("-wal", "-shm"):
        (tmp_path / ("ttywall.db" + ext)).unlink(missing_ok=True)
    with pytest.raises(StoreUnusable) as e:
        Database(tmp_path / "ttywall.db")
    assert "ttywall-backup-20260301T000000Z.zip" in str(e.value)
    (tmp_path / "ttywall.db").write_bytes(b"not a database at all" * 200)
    with pytest.raises(StoreUnusable) as e:
        Database(tmp_path / "ttywall.db")
    assert "20260301" in str(e.value)


def test_network_fs_of(tmp_path):
    from ttywall.settings.db import network_fs_of
    mounts = tmp_path / "mounts"
    mounts.write_text("overlay / overlay rw 0 0\n192.0.2.5:/export /srv/my\\040data nfs4 rw 0 0\n"
                      "tmpfs /srv/my\\040data/local tmpfs rw 0 0\n")
    assert network_fs_of("/srv/my data/ttywall", str(mounts)) == "nfs4"
    assert network_fs_of("/srv/my data/local/x", str(mounts)) is None
    assert network_fs_of("/etc", str(mounts)) is None
    assert network_fs_of("/etc", str(tmp_path / "missing")) is None


def test_network_fs_warning_logged_at_open(tmp_path, monkeypatch, caplog):
    import logging
    from ttywall.settings import db as dbmod
    monkeypatch.setattr(dbmod, "network_fs_of", lambda p, mounts_file="/proc/mounts": "nfs4")
    with caplog.at_level(logging.WARNING, logger=dbmod.log.name):
        dbmod.Database(tmp_path / "ttywall.db").close()
    assert any("network file system (nfs4)" in r.getMessage() for r in caplog.records)


def test_snapshot_plugin_origin_needs_a_bootstrap_file(tmp_path):
    """#540: ``TTYWALL_ALLOW_EXEC=file`` trusts origin ``file`` only while a bootstrap file is configured (it was
    applied at start); a ``file`` row with no file behind it (config removed, restored database) counts as ``ui``."""
    cfgfile = tmp_path / "ttywall.yaml"
    cfgfile.write_text("plugins: []\n")
    st = open_store(tmp_path, config_path=str(cfgfile))
    st.import_bootstrap({"plugins": [{"id": "clk", "type": "clock"}]})
    st.put_object("plugins", "clk2", {"id": "clk2", "type": "clock"})
    origins = {p.id: p.origin for p in st.snapshot().plugins}
    assert origins["clk"] == "file" and origins["clk2"] == "ui"
    st.close()
    st = open_store(tmp_path)  # same database, no bootstrap file configured
    assert st.get_object("plugins", "clk").origin == "file"
    assert {p.id: p.origin for p in st.snapshot().plugins} == {"clk": "ui", "clk2": "ui"}
    st.close()
