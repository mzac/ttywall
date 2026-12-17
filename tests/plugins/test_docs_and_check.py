"""Plugin documentation stays true: doctested examples, generated parts current, plugin-check green."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "scripts" / "plugin-check"


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), *args], cwd=ROOT, capture_output=True, text=True, timeout=300)


def test_doc_examples_run():
    text = (ROOT / "docs" / "plugins.md").read_text()
    blocks = re.findall(r"```python test\n(.*?)```", text, re.S)
    assert len(blocks) >= 2
    for i, code in enumerate(blocks):
        exec(compile(code, f"docs/plugins.md block {i}", "exec"), {})


def test_generated_docs_are_current():
    r = run("--all")
    assert r.returncode == 0, r.stdout + r.stderr


<<<<<<< HEAD
@pytest.mark.parametrize("name", ["homeassistant", "kubernetes", "icinga", "unifi", "librenms", "tailscale", "talos", "alerts", "promql", "http_json", "adguard", "pihole", "nut", "kuma", "gatus", "healthchecks", "netdata", "glances", "speedtest", "dns"])
=======
@pytest.mark.parametrize("name", ["homeassistant", "kubernetes", "icinga", "unifi", "librenms", "tailscale", "talos", "alerts", "promql", "http_json", "adguard", "pihole", "nut", "kuma", "gatus", "healthchecks", "adsb"])
>>>>>>> 5048cd1 (Plugin adsb: aircraft facts from a local decoder, list and stats widgets)
def test_builtin_plugins_pass_the_checklist(name):
    r = run(name, "--no-tests")  # their tests are the rest of this directory
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS   4 golden frames" in r.stdout and "PASS   7 registered" in r.stdout


def test_the_template_is_a_tested_plugin():
    r = run("example", "--template")  # runs the template's own tests too
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS   2 unit tests pass" in r.stdout


def test_check_fails_on_a_bad_plugin(dev_tmp):
    bad = dev_tmp / "bad.py"
    bad.write_text('''
import threading
import yaml
from ttywall.plugin_api import Plugin, Snapshot
from ttywall.core.state import Store
from ttywall.plugins._common import draw_table


class Bad(Plugin):
    name = "bad"
    title = "Bad"
    api = 1
    config_schema = {"type": "object", "properties": {"token": {"type": "string"}, "interval": {},
                                                      "token_file": {"type": "string"}}}
    secrets = {"token": "x"}

    async def poll(self, ctx):
        import aiohttp
        async with aiohttp.ClientSession() as s:
            await s.post("http://example.com", data=b"x")
        return Snapshot()
''')
    r = run("bad", "--file", str(bad), "--no-tests", "--tests", str(dev_tmp))
    assert r.returncode == 1
    for needle in ("additionalProperties", "secrets ['token']", "own ClientSession", "write call", "threading",
                   "ttywall.core.state", "golden", "imports yaml", "imports ttywall.plugins._common",
                   "declares ['interval', 'token_file']"):
        assert needle in r.stdout, needle


def test_unknown_plugin_is_an_error():
    r = run("nonesuch", "--no-tests")
    assert r.returncode != 0 and "not found" in (r.stdout + r.stderr)


def test_check_and_runtime_agree_on_the_common_options():
    import runpy

    from ttywall.plugins.base import RUNTIME_OPTIONS

    ns = runpy.run_path(str(CHECK), run_name="plugin_check_module")
    assert tuple(ns["RUNTIME_KEYS"]) == tuple(RUNTIME_OPTIONS)


def test_timezone_format_is_checked_and_offered_as_a_list():
    """`"format": "timezone"` (the clock's option): an unknown zone is refused on save; the web form draws the zone list."""
    import jsonschema
    import pytest as _pytest
    from ttywall.plugins.base import validate_options
    from ttywall.plugins.clock import ClockPlugin

    assert ClockPlugin.config_schema["properties"]["timezone"]["format"] == "timezone"
    validate_options(ClockPlugin, {"timezone": "Europe/Berlin"})
    with _pytest.raises(jsonschema.ValidationError) as e:
        validate_options(ClockPlugin, {"timezone": "Mars/Olympus_Mons"})
    assert e.value.validator == "format"
