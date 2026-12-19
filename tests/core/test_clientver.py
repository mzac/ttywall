"""Update tracking of display clients (#154): hello fields, the comparison, the upgrade command."""

from __future__ import annotations

from ttywall.core import clientver as cv

SHA = "a" * 64
SERVER = {"version": "0.2.0", "sha256": SHA, "build": "0.2.0+aaaaaaaaaaaa"}
FULL = {"client": "ttywall-tty/0.2.0", "sha256": SHA, "caps": ["blank", "font", "keys", "gfx"],
        "gfx": {"w": 1920, "h": 1080, "bpp": 32, "fmt": "xrgb8888", "tc": True, "layer": True}}


def test_parse_version():
    assert cv.parse_version("ttywall-tty/0.2.0") == (0, 2, 0)
    assert cv.parse_version("0.10.1+abc") == (0, 10, 1)
    assert cv.parse_version("e2e/0") == (0,)
    assert cv.parse_version(None) is None and cv.parse_version("nothing") is None


def test_clean_hello_keeps_only_well_formed_fields():
    assert cv.clean_hello({"sha256": SHA, "build": "0.2.0+abc123"}) == {"sha256": SHA, "build": "0.2.0+abc123"}
    assert cv.clean_hello({"sha256": "XYZ", "build": "<b>x</b>"}) == {}
    assert cv.clean_hello({"sha256": 5, "build": ["x"]}) == {}
    assert cv.clean_hello({}) == {}


def test_up_to_date():
    a = cv.assess(FULL, SERVER)
    assert a["status"] == cv.UP_TO_DATE and a["label"] == "up to date" and a["outdated"] is False and a["missing"] == []


def test_old_client_without_the_fields_is_unknown():
    a = cv.assess({"client": "ttywall-tty/0.1.0", "caps": ["blank"]}, SERVER, {"keys"})
    assert a["status"] == cv.UNKNOWN and a["outdated"] is True and a["client_version"] == "0.1.0"
    assert a["missing"] == ["keys"] and a["changes"][0].startswith("client 0.1.0 → 0.2.0+aaaaaaaaaaaa")
    assert cv.assess({}, SERVER)["status"] == cv.UNKNOWN and cv.assess({}, SERVER)["outdated"] is False  # never connected


def test_different_file_is_update_or_newer():
    a = cv.assess({**FULL, "sha256": "b" * 64, "build": "0.2.0+bbbbbbbbbbbb"}, SERVER)
    assert a["status"] == cv.UPDATE and a["outdated"]
    assert a["changes"] == ["client build 0.2.0+bbbbbbbbbbbb → 0.2.0+aaaaaaaaaaaa"]
    old = cv.assess({**FULL, "client": "ttywall-tty/0.1.9", "sha256": "b" * 64}, SERVER)  # no build file: hash prefix
    assert old["status"] == cv.UPDATE and old["changes"][0] == "client build 0.1.9+bbbbbbbbbbbb → 0.2.0+aaaaaaaaaaaa"
    new = cv.assess({**FULL, "client": "ttywall-tty/0.3.0", "sha256": "b" * 64}, SERVER)
    assert new["status"] == cv.NEWER and new["label"] == "newer than server" and new["outdated"] is False


def test_features_count_only_when_the_display_settings_ask_for_them():
    h = {**FULL, "caps": ["blank"], "gfx": {"w": 64, "h": 64, "bpp": 32, "fmt": "xrgb8888", "tc": False, "layer": False}}
    # text mode, keyboard off: nothing is asked, nothing is missing
    assert cv.assess(h, SERVER)["status"] == cv.UP_TO_DATE
    a = cv.assess(h, SERVER, {"keys", "gfx"})
    assert a["status"] == cv.FEATURES and a["missing"] == ["keys", "truecolour", "layer"] and a["outdated"] is False
    assert a["label"] == "features missing" and len(a["changes"]) == 3 and all(c.startswith("lacks ") for c in a["changes"])
    # graphics mode on a console without a framebuffer: missing, and the client's own reason is shown
    h2 = {**FULL, "caps": ["blank", "keys"], "gfx_error": "no /dev/fb0"}
    h2.pop("gfx")
    a2 = cv.assess(h2, SERVER, {"keys", "gfx"})
    assert a2["status"] == cv.FEATURES and a2["missing"] == ["gfx"] and "no /dev/fb0" in a2["changes"][0]
    assert cv.assess(h2, SERVER, {"keys"})["status"] == cv.UP_TO_DATE


def test_wanted_follows_the_display_settings():
    from ttywall.config import DisplayConfig, KeyboardConfig

    assert cv.wanted(None) == set()
    # keyboard navigate is the default, text mode, console switching allowed (#272)
    assert cv.wanted(DisplayConfig(id="d")) == {"keys", "vtlock"}
    assert cv.wanted(DisplayConfig(id="d", lock_vt=True)) == {"keys"}
    assert cv.wanted(DisplayConfig(id="d", keyboard=KeyboardConfig(mode="off"))) == {"vtlock"}
    assert cv.wanted(DisplayConfig(id="d", mode="graphics")) == {"keys", "gfx", "vtlock"}
    assert cv.wanted(DisplayConfig(id="d"), "graphics") == {"keys", "gfx", "vtlock"}  # the effective mode wins


def test_a_client_older_than_the_console_lock_setting_is_named():
    # #272: switching allowed by the server, but an older client (no vtlock) still locks by its own default
    a = cv.assess({**FULL, "sha256": "e" * 64, "caps": ["blank", "font", "keys"]}, SERVER, {"vtlock"})
    assert a["missing"] == ["vtlock"] and any("lock_vt = no" in c for c in a["changes"])
    assert cv.assess({**FULL, "caps": ["blank", "vtlock"]}, SERVER, {"vtlock"})["missing"] == []
    assert cv.assess({**FULL, "caps": []}, SERVER, {"vtlock"})["missing"] == []  # --view: no console of its own


def test_no_client_files_on_the_server_is_unknown():
    assert cv.assess(FULL, None)["status"] == cv.UNKNOWN


def test_upgrade_command_uses_the_servers_own_url():
    cmd = cv.upgrade_command("https://192.0.2.10:8443")
    assert "https://192.0.2.10:8443/client/install.sh" in cmd and cmd.rstrip().endswith("--upgrade")
    assert "sha256sum" not in cmd
    lines = cv.upgrade_command("https://192.0.2.10:8443", "c" * 64).splitlines()
    assert lines[1] == f'echo "{"c" * 64}  ttywall-client-install.sh" | sha256sum -c' and len(lines) == 3
    assert cv.upgrade_command(None) is None
