"""M9: Home Assistant app mode: ingress sign-in (only from the Supervisor peer), roles, options, MQTT from the
Supervisor, first-run setup off, local users."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml

from tests.web.conftest import build_env
from ttywall import hamode
from ttywall.hamode import HaMode

HDR = {"X-Remote-User-Id": "u-1", "X-Remote-User-Name": "alice", "X-Remote-User-Display-Name": "Alice"}


def ha(peers=("127.0.0.1",), **opts) -> HaMode:
    return HaMode(True, opts, peers)


async def test_ingress_signs_in_from_the_supervisor_peer_only():
    e = await build_env(ha=ha())
    try:
        r = await e.client.get("/api/v1/auth/me", headers=HDR)
        assert r.status == 200
        d = await r.json()
        assert d["user"]["name"] == "alice" and d["user"]["role"] == "admin"  # empty ha_admins: every HA admin
        assert d["csrf_token"]
        # the same user is found again, no second row
        await e.client.get("/api/v1/auth/me", headers=HDR)
        assert e.settings.db.one("SELECT count(*) c FROM users WHERE name='alice'")["c"] == 1
        assert e.settings.db.one("SELECT count(*) c FROM identities WHERE provider='home-assistant'")["c"] == 1
        # the user has no usable password
        r = await e.client.post("/api/v1/auth/login", json={"username": "alice", "password": "anything-at-all"})
        assert r.status == 401
    finally:
        await e.client.close()
        e.settings.close()


async def test_forged_remote_user_header_on_the_direct_port_is_ignored():
    e = await build_env(ha=ha(peers=("172.30.32.2",)))  # the test client is 127.0.0.1: not the Supervisor
    try:
        r = await e.client.get("/api/v1/auth/me", headers=HDR)
        assert r.status == 401
        r = await e.client.get("/", headers=HDR, allow_redirects=False)
        assert r.status == 302 and "login" in r.headers["Location"]
        r = await e.client.get("/api/v1/auth/me", headers={**HDR, "X-Remote-User-Name": "admin"})
        assert r.status == 401
        assert e.settings.db.one("SELECT count(*) c FROM users WHERE name='alice'")["c"] == 0
        # nor is X-Ingress-Path believed
        r = await e.client.get("/login", headers={"X-Ingress-Path": "/api/hassio_ingress/abc"})
        assert "/api/hassio_ingress/abc" not in await r.text()
    finally:
        await e.client.close()
        e.settings.close()


async def test_ingress_path_prefix_and_framing():
    e = await build_env(ha=ha())
    try:
        r = await e.client.get("/", headers={**HDR, "X-Ingress-Path": "/api/hassio_ingress/tok"})
        assert r.status == 200
        page = await r.text()
        assert 'href="static/app.css?v=' in page and "/api/hassio_ingress" not in page  # relative URLs only
        assert 'id="logout"' not in page and 'href="password"' not in page  # Home Assistant did the sign-in
        assert "signed in by Home Assistant" in page and 'href="about"' in page and 'href="/' not in page
        assert "frame-ancestors" not in r.headers["Content-Security-Policy"]
        assert "X-Frame-Options" not in r.headers
    finally:
        await e.client.close()
        e.settings.close()
    d = await build_env(ha=ha(peers=("172.30.32.2",)))
    try:
        r = await d.client.get("/login")  # the direct port stays unframeable
        assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
        assert r.headers["X-Frame-Options"] == "DENY"
    finally:
        await d.client.close()
        d.settings.close()


async def test_roles_from_ha_admins_and_last_admin_is_kept():
    e = await build_env(ha=ha(ha_admins=["Alice"]), preset=None)
    try:
        r = await e.client.get("/api/v1/auth/me", headers=HDR)
        assert (await r.json())["user"]["role"] == "admin"
        bob = {"X-Remote-User-Id": "u-2", "X-Remote-User-Name": "bob"}
        r = await e.client.get("/api/v1/auth/me", headers=bob)
        assert (await r.json())["user"]["role"] == "viewer"
        r = await e.client.get("/api/v1/users", headers=bob)
        assert r.status == 403
        # alice is dropped from the list: she is the last active administrator, so she stays one
        e.auth.ha = ha(ha_admins=["someone-else"])
        r = await e.client.get("/api/v1/auth/me", headers=HDR)
        assert (await r.json())["user"]["role"] == "admin"
        # with a second administrator she is demoted
        e.settings.db.execute("UPDATE users SET role='admin' WHERE name='bob'")
        r = await e.client.get("/api/v1/auth/me", headers=HDR)
        assert (await r.json())["user"]["role"] == "viewer"
    finally:
        await e.client.close()
        e.settings.close()


async def test_a_local_account_is_never_taken_over_by_a_same_named_ha_user():
    e = await build_env(ha=ha(), preset="a-long-preset-password")
    try:
        r = await e.client.get("/api/v1/auth/me", headers={"X-Remote-User-Id": "u-9", "X-Remote-User-Name": "admin"})
        d = await r.json()
        assert d["user"]["name"] == "admin@ha"
        assert e.auth.user_by_name("admin")["password_hash"]
    finally:
        await e.client.close()
        e.settings.close()


async def test_ingress_post_needs_csrf_but_not_a_matching_origin():
    e = await build_env(ha=ha())
    try:
        body = {"name": "carol", "password": "a long enough password", "role": "viewer"}
        r = await e.client.post("/api/v1/users", json=body, headers={**HDR, "Origin": "https://ha.example.com"})
        assert r.status == 403 and (await r.json())["error"]["code"] == "csrf"
        csrf = (await (await e.client.get("/api/v1/auth/me", headers=HDR)).json())["csrf_token"]
        r = await e.client.post("/api/v1/users", json=body,
                                headers={**HDR, "Origin": "https://ha.example.com", "X-CSRF-Token": csrf})
        assert r.status == 201
        # carol signs in locally on the direct port
        r = await e.client.post("/api/v1/auth/login", json={"username": "carol", "password": body["password"]})
        assert r.status == 200
    finally:
        await e.client.close()
        e.settings.close()


async def test_app_mode_has_no_first_run_admin():
    e = await build_env(ha=ha(peers=("172.30.32.2",)), preset=None)
    try:
        assert e.settings.db.one("SELECT count(*) c FROM users")["c"] == 0
        assert not e.auth.setup_pending
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
        assert r.status == 401
        r = await e.client.get("/api/v1/auth/methods")
        assert "default_admin" not in await r.json()
    finally:
        await e.client.close()
        e.settings.close()


async def test_user_create_validation(env):
    ok = {"name": "dave", "password": "a long enough password", "role": "viewer"}
    r = await env.client.post("/api/v1/users", json={**ok, "password": "short"}, headers=env.hdr())
    assert r.status == 422
    r = await env.client.post("/api/v1/users", json={**ok, "role": "root"}, headers=env.hdr())
    assert r.status == 422
    r = await env.client.post("/api/v1/users", json={**ok, "name": "a b"}, headers=env.hdr())
    assert r.status == 422
    assert (await env.client.post("/api/v1/users", json=ok, headers=env.hdr())).status == 201
    assert (await env.client.post("/api/v1/users", json=ok, headers=env.hdr())).status == 409


# ---- options, detection, Supervisor MQTT -----------------------------------------------------


def test_detect(tmp_path):
    opt = tmp_path / "options.json"
    opt.write_text(json.dumps({"log_level": "debug", "ha_admins": ["Alice"], "homeassistant_via_supervisor": True}))
    env = {"TTYWALL_HA_OPTIONS_FILE": str(opt), "SUPERVISOR_TOKEN": "tok"}
    m = hamode.detect(env)
    assert m.enabled and m.log_level == "DEBUG" and m.admins == {"alice"} and m.supervisor_proxy
    assert m.ingress_peers == ("172.30.32.2",)
    assert not hamode.detect({**env, "TTYWALL_HA_MODE": "false"}).enabled
    assert not hamode.detect({"TTYWALL_HA_OPTIONS_FILE": str(opt)}).enabled  # no Supervisor token
    assert not hamode.detect({"SUPERVISOR_TOKEN": "t", "TTYWALL_HA_OPTIONS_FILE": str(tmp_path / "nope")}).enabled
    assert hamode.detect({"TTYWALL_HA_MODE": "true", "TTYWALL_HA_OPTIONS_FILE": str(tmp_path / "nope")}).enabled
    opt.write_text("not json")
    assert hamode.detect(env).options == {}


class _Supervisor(BaseHTTPRequestHandler):
    seen: list[str] = []

    def do_GET(self):  # noqa: N802
        _Supervisor.seen.append(self.headers.get("Authorization", ""))
        if self.path != "/services/mqtt" or self.headers.get("Authorization") != "Bearer sup-token":
            self.send_response(401)
            self.end_headers()
            return
        body = json.dumps({"result": "ok", "data": {"host": "broker.example.net", "port": 1883, "ssl": False,
                                                    "username": "addons", "password": "pw-from-supervisor",
                                                    "protocol": "3.1.1"}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def supervisor():
    srv = HTTPServer(("127.0.0.1", 0), _Supervisor)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_fetch_mqtt_from_the_supervisor(supervisor):
    m = HaMode(True, {}, supervisor_url=supervisor)
    d = hamode.fetch_mqtt(m, "sup-token")
    assert d == {"host": "broker.example.net", "port": 1883, "tls": False, "username": "addons",
                 "password": "pw-from-supervisor"}
    assert hamode.fetch_mqtt(m, "wrong") is None
    assert hamode.fetch_mqtt(HaMode(True, {}, supervisor_url="http://127.0.0.1:9"), "x") is None
    assert hamode.fetch_mqtt(HaMode(), "sup-token") is None


def test_supervisor_mqtt_reaches_the_config_in_memory_only(tmp_path):
    from ttywall.control.mqtt import resolve_credentials
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    try:
        st.mqtt_auto = {"host": "broker.example.net", "port": 1883, "tls": False, "username": "addons",
                        "password": "pw-from-supervisor"}
        cfg = st.snapshot()
        assert cfg.mqtt["host"] == "broker.example.net" and cfg.mqtt["username"] == "addons"
        assert "password" not in cfg.mqtt
        user, pw = resolve_credentials(cfg.mqtt, cfg.secret_lookup("settings", "mqtt"))
        assert (user, pw) == ("addons", "pw-from-supervisor")
        # nothing was stored; the web interface still shows MQTT as not set by hand
        assert "mqtt" not in dict(st.sections())
        assert b"pw-from-supervisor" not in (tmp_path / "ttywall.db").read_bytes()
        exported = yaml.safe_dump(st.export())
        assert "pw-from-supervisor" not in exported and "broker.example.net" not in exported  # not a stored setting
        # a section entered by hand wins, and the Supervisor's password is not handed to that other broker
        st.set_section("mqtt", {"host": "own.example.com"})
        cfg = st.snapshot()
        assert cfg.mqtt["host"] == "own.example.com" and "username" not in cfg.mqtt
        _user, pw = resolve_credentials(cfg.mqtt, cfg.secret_lookup("settings", "mqtt"))
        assert pw != "pw-from-supervisor"
    finally:
        st.close()


# ---- entrypoint ------------------------------------------------------------------------------


def test_prepare_as_root_creates_and_chowns(tmp_path, monkeypatch):
    from ttywall import entrypoint

    d = tmp_path / "data"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "f").write_text("x")
    calls = []
    monkeypatch.setattr(entrypoint.os, "lchown", lambda p, u, g: calls.append((p, u, g)))
    entrypoint.prepare_as_root({"TTYWALL_DATA_DIR": str(d)}, uid=10001, gid=10001)
    assert {c[0] for c in calls} >= {str(d), str(d / "sub"), str(d / "sub" / "f")}
    assert all(c[1:] == (10001, 10001) for c in calls)
    assert (d.stat().st_mode & 0o777) == 0o750
    entrypoint.prepare_as_root({"TTYWALL_DATA_DIR": str(tmp_path / "new")}, uid=10001, gid=10001)
    assert (tmp_path / "new").is_dir()


def test_drop_privileges_order(monkeypatch):
    from ttywall import entrypoint

    seq = []
    monkeypatch.setattr(entrypoint.os, "setgroups", lambda g: seq.append(("groups", tuple(g))))
    monkeypatch.setattr(entrypoint.os, "setgid", lambda g: seq.append(("gid", g)))
    monkeypatch.setattr(entrypoint.os, "setuid", lambda u: seq.append(("uid", u)))
    monkeypatch.setattr(entrypoint.os, "getuid", lambda: 10001)
    monkeypatch.setattr(entrypoint.os, "geteuid", lambda: 10001)
    entrypoint.drop_privileges()
    assert seq == [("groups", ()), ("gid", 10001), ("uid", 10001)]  # groups and gid first: setuid is final


def test_cli_as_root_acts_as_the_data_directory_owner(tmp_path, monkeypatch):
    import os

    from ttywall import entrypoint

    d = tmp_path / "data"
    d.mkdir()
    dropped = []
    monkeypatch.setattr(entrypoint, "drop_privileges", lambda u, g: dropped.append((u, g)))
    monkeypatch.setattr(entrypoint.os, "geteuid", lambda: 0)
    real_stat = os.stat

    def fake_stat(p, *a, **k):
        st = real_stat(p, *a, **k)
        owner = 10001 if str(p) == str(d) else 0  # whoever runs the tests: d belongs to 10001, the rest to root
        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, owner, owner) + tuple(st)[6:])

    monkeypatch.setattr(entrypoint.os, "stat", fake_stat)
    entrypoint.cli_as_data_owner(["--data-dir", str(d), "list"], env={})
    assert dropped == [(10001, 10001)]
    entrypoint.cli_as_data_owner([f"--data-dir={d}"], env={"TTYWALL_NO_DROP": "1"})
    entrypoint.cli_as_data_owner(["--data-dir", str(tmp_path)], env={})  # owned by root: unchanged
    entrypoint.cli_as_data_owner([], env={"TTYWALL_DATA_DIR": str(tmp_path / "missing")})
    assert dropped == [(10001, 10001)]
    entrypoint.cli_as_data_owner([], env={"TTYWALL_DATA_DIR": str(d)})
    assert dropped == [(10001, 10001)] * 2


def test_cli_command_is_imported_before_the_switch_to_the_data_owner(monkeypatch):
    """After the switch the source tree may be unreadable (a checkout under /root): the command's module must
    already be loaded, or the command dies with ModuleNotFoundError."""
    import sys

    from ttywall import app, entrypoint

    seen = {}

    def fake_switch(argv, env=None):
        seen["loaded"] = {m for m in ("ttywall.admin_cli", "ttywall.backup_cli", "ttywall.settings.cli")
                          if m in sys.modules}
        raise SystemExit(0)

    monkeypatch.setattr(entrypoint, "cli_as_data_owner", fake_switch)
    for cmd, mod in (("users", "ttywall.admin_cli"), ("backup", "ttywall.backup_cli"),
                     ("config", "ttywall.settings.cli")):
        monkeypatch.delitem(sys.modules, mod, raising=False)
        seen.clear()
        try:
            app.main([cmd, "--help"])
        except SystemExit:
            pass
        assert mod in seen["loaded"], cmd
