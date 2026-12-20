from __future__ import annotations

import pytest

from ttywall.config import (
    ConfigError,
    build_config,
    get_secret,
    get_value,
    load_config,
    load_config_or_exit,
    parse_duration,
    parse_listen,
)
from ttywall.core.severity import Severity

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample desk-1"

FULL = f"""
server:
  ssh: {{listen: "0.0.0.0:2222", host_key_file: /secrets/ssh/host_key}}
  http: {{listen: "127.0.0.1:9090"}}
  timezone: America/New_York
  theme: dark16
displays:
  desk-1:
    pages: [overview, net]
    rotate: 30s
  laptop: {{}}
mqtt:
  host: mqtt.example.com
  port: 1883
  username_file: /secrets/mqtt/username
  password_env: MQTT_PW
  discovery_prefix: homeassistant
  instance: ttywall
problems: {{ack_ttl: 24h, mute_default: 30m, flash_decay: 10m, flash: {{crit: until_ack, warn: none}}}}
plugins:
  - {{id: clock, type: clock}}
  - id: icinga
    type: icinga
    url: https://icinga.example.com:5665
    password_file: /secrets/icinga/password
rules:
  - {{match: {{source: k8s, key: "pod/ci/*"}}, action: ignore}}
  - {{match: {{labels: {{type: ap}}}}, cap: warn}}
pages:
  overview:
    grid: {{cols: 12, rows: 12}}
    boxes:
      - {{widget: problems, at: [0, 0, 6, 3]}}
      - {{widget: clock.time, at: [6, 0, 3, 3], title: Time}}
  net:
    boxes: []
"""


def test_full_config(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(FULL)
    c = load_config(p)
    assert (c.ssh_host, c.ssh_port, c.http_host, c.http_port) == ("0.0.0.0", 2222, "127.0.0.1", 9090)
    assert c.timezone == "America/New_York"
    assert c.displays["desk-1"].pages == ("overview", "net")
    assert c.displays["desk-1"].rotate == 30
    assert c.page_names_for("laptop") == ["overview", "net"]
    assert c.problems.ack_ttl == 86400 and c.problems.mute_default == 1800
    assert c.problems.flash.flash_decay == 600
    assert c.problems.flash.mode(Severity.CRIT) == "until_ack"
    assert [x.id for x in c.plugins] == ["clock", "icinga"]
    assert c.plugins[1].raw["url"].startswith("https://")
    assert len(c.rules) == 2 and c.mqtt["host"] == "mqtt.example.com"


def test_empty_and_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    p = tmp_path / "c.yaml"
    p.write_text("")
    c = load_config(p)
    assert c.ssh_port == 2222 and c.http_port == 8080 and c.timezone == "UTC"
    assert c.problems.ack_ttl == 86400


def test_timezone_precedence(monkeypatch):
    """general.timezone (the web setting) > server.timezone / top-level timezone > TZ (IANA only) > UTC."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    assert build_config({}).timezone == "Europe/Berlin"
    assert build_config({"server": {"timezone": "Asia/Tokyo"}}).timezone == "Asia/Tokyo"
    assert build_config({"server": {"timezone": "Asia/Tokyo"}, "general": {"timezone": "America/Toronto"}}).timezone \
        == "America/Toronto"
    monkeypatch.setenv("TZ", "CET-1CEST")   # a POSIX rule, not a zone name
    assert build_config({}).timezone == "UTC"


def test_secrets_lazy(tmp_path, monkeypatch):
    sec = tmp_path / "pw"
    sec.write_text("hunter2\n")
    c = build_config({"mqtt": {"host": "h", "password_file": str(tmp_path / "missing")}})
    # loading never touches the secret
    assert c.mqtt["password_file"].endswith("missing")
    with pytest.raises(ConfigError) as ei:
        get_secret(c.mqtt, "password")
    assert "password_file" in str(ei.value)
    assert get_secret({"password_file": str(sec)}, "password") == "hunter2"
    monkeypatch.setenv("TTYWALL_TEST_PW", "abc")
    assert get_secret({"password_env": "TTYWALL_TEST_PW"}, "password") == "abc"
    with pytest.raises(ConfigError):
        get_secret({"password_env": "TTYWALL_TEST_UNSET"}, "password")
    assert get_secret({}, "password") is None
    with pytest.raises(ConfigError):
        get_secret({}, "password", required=True)
    # literal secrets are not accepted, literal plain values are
    assert get_secret({"password": "x"}, "password") is None
    assert get_value({"username": "u"}, "username") == "u"
    assert get_value({}, "username", "d") == "d"


@pytest.mark.parametrize(
    "bad",
    [
        {"bogus": 1},
        {"server": {"ssh": {"listen": 5}}},
        {"displays": {"d": {"public_key": KEY}}},  # SSH keys are gone: displays use API keys
        {"displays": {"bad id!": {}}},
        {"displays": {"d": {"pages": ["nope"]}}},
        {"mqtt": {"port": 1883}},
        {"mqtt": {"host": "h", "port": 0}},
        {"problems": {"ack_ttl": "soon"}},
        {"problems": {"flash": {"crit": "always"}}},
        {"plugins": [{"type": "clock"}]},
        {"plugins": [{"id": "a", "type": "x"}, {"id": "a", "type": "y"}]},
        {"rules": [{"match": {}}]},
        {"rules": [{"match": {}, "cap": "loud"}]},
        {"pages": {"p": {"boxes": [{"widget": "w", "at": [0, 0, 1]}]}}},
        {"pages": {"p": {"grid": {"cols": 4, "rows": 4}, "boxes": [{"widget": "w", "at": [3, 0, 2, 1]}]}}},
        [],
    ],
)
def test_bad_configs(bad):
    with pytest.raises(ConfigError):
        build_config(bad)


def test_error_message_lists_path():
    with pytest.raises(ConfigError) as ei:
        build_config({"mqtt": {"host": "h", "port": 99999}, "bogus": 1})
    msg = str(ei.value)
    assert "mqtt.port" in msg and "bogus" in msg


def test_load_errors(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.yaml")
    p = tmp_path / "bad.yaml"
    p.write_text("a: [unclosed\n")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(p)


def test_exit_on_bad_config(tmp_path, capsys):
    p = tmp_path / "bad.yaml"
    p.write_text("bogus: 1\n")
    with pytest.raises(SystemExit) as ei:
        load_config_or_exit(p)
    assert ei.value.code == 2
    assert "config error" in capsys.readouterr().err


def test_durations_and_listen():
    assert parse_duration("5m") == 300 and parse_duration(7) == 7 and parse_duration("2d") == 172800
    assert parse_duration("1.5h") == 5400 and parse_duration("45") == 45
    for bad in ("x", "-1", True, -3, None):
        with pytest.raises(ConfigError):
            parse_duration(bad)
    assert parse_listen("[::]:2200", 1) == ("::", 2200)
    assert parse_listen(":9", 1) == ("0.0.0.0", 9)
    assert parse_listen("host", 5) == ("host", 5)
    with pytest.raises(ConfigError):
        parse_listen("h:abc", 1)


def test_general_time_format():
    assert build_config({}).time_format == "24h"
    assert build_config({"general": {"time_format": "12h"}}).time_format == "12h"
    with pytest.raises(Exception):
        build_config({"general": {"time_format": "13h"}})


def test_header_clock_12h():
    from ttywall.render import widgets as W
    t = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC
    assert W.format_clock(t, "UTC")[1] == "08:00:00" and W.format_clock(t, "UTC", "12h")[1] == "8:00:00 AM"
    assert W.format_clock(t + 4 * 3600, "UTC", "12h")[1] == "12:00:00 PM"
    assert W.format_clock(t + 16 * 3600 - 1, "UTC", "12h")[1] == "11:59:59 PM"
    assert W.format_clock(t + 16 * 3600, "UTC", "12h")[1] == "12:00:00 AM"
    assert W.format_hhmm(t + 13 * 3600, "UTC", "12h") == "9:00 PM" and W.format_hhmm(t, "UTC") == "08:00"


def test_header_clock_options():
    from ttywall.render import widgets as W
    from ttywall.render.cells import Canvas
    from ttywall.render.info import HeaderInfo
    from ttywall.core.state import Store
    c = build_config({})
    assert (c.header_clock, c.header_date, c.header_seconds, c.header_spinner) == ("center", True, True, False)
    with pytest.raises(Exception):
        build_config({"general": {"header_clock": "top"}})
    t = 1_800_000_000.0

    def row(**kw):
        from ttywall.render.cells import Grid
        g = Grid(120, 1)
        cv = Canvas(g)
        W.draw_header(cv, Store(), HeaderInfo("d", "ops", 0, 1, t, **kw))
        return g.row_text(0)
    centre = row()
    assert "08:00:00" in centre and "2027-01-15" in centre
    left = row(header_clock="left")
    assert 0 < left.index("2027") < centre.index("2027")
    right = row(header_clock="right")
    assert right.rstrip().endswith("08:00:00") and right.index("CRIT") < right.index("2027")
    assert "08:00" not in row(header_clock="off") and "2027" not in row(header_clock="off")
    assert "08:00:00" not in row(header_seconds=False) and "08:00" in row(header_seconds=False)
    assert "2027" not in row(header_date=False)
    assert row(header_spinner=True).count("|") >= 1
