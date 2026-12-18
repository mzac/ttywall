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
    a = cv.assess({"client": "ttywall-tty/0.1.0", "caps": ["blank"]}, SERVER)
    assert a["status"] == cv.UNKNOWN and a["outdated"] is True and a["client_version"] == "0.1.0"
    assert "keys" in a["missing"]
    assert cv.assess({}, SERVER)["status"] == cv.UNKNOWN and cv.assess({}, SERVER)["outdated"] is False  # never connected


def test_different_file_is_update_or_newer():
    a = cv.assess({**FULL, "sha256": "b" * 64}, SERVER)
    assert a["status"] == cv.UPDATE and a["outdated"] and a["changes"][0] == "client 0.2.0 -> 0.2.0"
    old = cv.assess({**FULL, "client": "ttywall-tty/0.1.9", "sha256": "b" * 64}, SERVER)
    assert old["status"] == cv.UPDATE and old["changes"][0] == "client 0.1.9 -> 0.2.0"
    new = cv.assess({**FULL, "client": "ttywall-tty/0.3.0", "sha256": "b" * 64}, SERVER)
    assert new["status"] == cv.NEWER and new["label"] == "newer than server" and new["outdated"] is False


def test_features_missing_on_a_current_client():
    h = {**FULL, "caps": ["blank"], "gfx": {"w": 64, "h": 64, "bpp": 32, "fmt": "xrgb8888", "tc": False, "layer": False}}
    a = cv.assess(h, SERVER)
    assert a["status"] == cv.FEATURES and a["missing"] == ["keys", "truecolour", "layer"] and a["outdated"] is False
    assert a["label"] == "features missing" and a["changes"]
    # no framebuffer and the client said so: not a missing feature
    h2 = {**FULL, "caps": ["blank", "keys"], "gfx_error": "no framebuffer"}
    h2.pop("gfx")
    assert cv.assess(h2, SERVER)["status"] == cv.UP_TO_DATE


def test_no_client_files_on_the_server_is_unknown():
    assert cv.assess(FULL, None)["status"] == cv.UNKNOWN


def test_upgrade_command_uses_the_servers_own_url():
    cmd = cv.upgrade_command("https://192.0.2.10:8443")
    assert "https://192.0.2.10:8443/client/install.sh" in cmd and cmd.rstrip().endswith("--upgrade")
    assert cv.upgrade_command(None) is None
