"""Documentation checks of docs/architecture.md 19.1/19.2 (issue #80), dry: nothing is installed or started.

README quick-start and the commands AGENTS.md quotes must still parse and point at things that exist; no address or
domain outside the documentation allow-list in tracked files; fixtures stay scrubbed; llms.txt matches the docs.
"""

from __future__ import annotations

import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


scan_addresses = _load("scan_addresses", "scan-addresses.py")
scrub_fixture = _load("scrub_fixture", "scrub-fixture.py")


def fenced_blocks(path: str, lang: tuple[str, ...] = ("bash", "sh", "")) -> list[str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    return [body for fence, body in re.findall(r"^```(\w*)\n(.*?)^```", text, re.S | re.M) if fence in lang]


def command_lines(block: str) -> list[str]:
    out = []
    for line in block.splitlines():
        line = line.split("  #")[0].rstrip() if "  #" in line else line.rstrip()
        if line.strip() and not line.lstrip().startswith("#"):
            out.append(line)
    return out


# --- README quick-start and AGENTS.md commands ------------------------------------------------------------------

def test_readme_shell_blocks_parse():
    blocks = fenced_blocks("README.md", ("bash", "sh"))
    assert len(blocks) >= 3, "README lost its install blocks"
    for block in blocks:
        r = subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True)
        assert r.returncode == 0, f"README block does not parse:\n{block}\n{r.stderr}"


def test_readme_quick_start_names_what_exists():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docker compose up" in text and "helm install" in text
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
    for var in ("TTYWALL_SECRET_KEY", "TTYWALL_ADMIN_PASSWORD", "TTYWALL_DISPLAY_BIND"):
        assert var in text and var in compose, f"{var}: quick-start and compose.yml disagree"
    assert (ROOT / "charts/ttywall/Chart.yaml").is_file()
    for ref in re.findall(r"^\s*(?:\./)?(scripts/[\w.-]+)", "\n".join(fenced_blocks("README.md")), re.M):
        assert (ROOT / ref).is_file(), f"README quotes {ref}, which is gone"


def test_readme_helm_install_matches_chart_values():
    text = "\n".join(fenced_blocks("README.md", ("bash", "sh")))
    values = (ROOT / "charts/ttywall/values.yaml").read_text(encoding="utf-8")
    for key in re.findall(r"--set\s+([\w.]+?)=", text):
        top = key.split(".")[0]
        assert re.search(rf"^{top}:", values, re.M), f"README sets {key}, values.yaml has no {top}"


def agents_commands() -> list[str]:
    cmds: list[str] = []
    for block in fenced_blocks("AGENTS.md"):
        cmds += command_lines(block)
    return cmds


def test_agents_commands_exist():
    cmds = agents_commands()
    assert any("pytest" in c for c in cmds) and any(c.startswith("scripts/plugin-check") for c in cmds)
    dev_sh = (ROOT / "scripts/dev.sh").read_text(encoding="utf-8")
    for cmd in cmds:
        try:
            words = shlex.split(cmd.replace("<name>", "NAME"))
        except ValueError as e:
            pytest.fail(f"AGENTS.md command does not parse: {cmd}: {e}")
        for w in words:
            if w.startswith(("scripts/", "tests/")):
                assert (ROOT / w).exists(), f"AGENTS.md quotes {w}, which is gone ({cmd})"
        if words[0] == "scripts/dev.sh":
            assert re.search(rf"^\s*{re.escape(words[1])}\)", dev_sh, re.M), f"dev.sh has no {words[1]!r}"


def test_agents_and_contributing_paths_in_text_exist():
    for doc in ("AGENTS.md", "CONTRIBUTING.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for ref in set(re.findall(r"`((?:scripts|docs|examples|tests)/[\w./-]+[\w])`", text)):
            if any(c in ref for c in "*<>"):
                continue
            assert (ROOT / ref).exists(), f"{doc} mentions {ref}, which is gone"


def test_plugin_check_runs():
    r = subprocess.run([sys.executable, str(ROOT / "scripts/plugin-check"), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "--write-docs" in r.stdout


# --- address scan -----------------------------------------------------------------------------------------------

def test_scan_catches_unreserved_addresses_and_domains():
    hits = scan_addresses.scan("ssh 8.8.8.8 and 2606:4700::1111 and host.corp-real.com ok 192.0.2.7 2001:db8::1 a.example.net 10.0.0.1")
    kinds = {(k, m) for _n, k, m in hits}
    assert ("ipv4", "8.8.8.8") in kinds
    assert ("ipv6", "2606:4700::1111") in kinds
    assert ("domain", "host.corp-real.com") in kinds
    assert len(hits) == 3, hits  # nothing from the reserved ones


def test_scan_ignores_code_attribute_access_but_reads_strings(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('x = request.app.name\ny = "https://real-host.io/x"  # 8.8.4.4\n')
    got = {m for _n, _k, m in scan_addresses.scan_file(f)}
    assert got == {"real-host.io", "8.8.4.4"}


def test_tracked_files_have_only_documentation_addresses():
    found = []
    for path in scan_addresses.tracked_files():
        for n, kind, match in scan_addresses.scan_file(path):
            found.append(f"{path.relative_to(ROOT)}:{n}: {kind} {match}")
    assert not found, (
        "addresses/domains outside the documentation allow-list (CLAUDE.md public-repo rules); use 192.0.2.0/24, "
        "example.com/.net or extend DOMAIN_OK_SUFFIX in scripts/scan-addresses.py for a public software host:\n"
        + "\n".join(found[:40])
    )


# --- fixture scrubber -------------------------------------------------------------------------------------------

def test_committed_fixtures_are_scrubbed():
    files = sorted((ROOT / "tests").rglob("fixtures/*.json"))
    assert files
    for f in files:
        import json
        left = scrub_fixture.problems(json.loads(f.read_text(encoding="utf-8")))
        assert not left, f"{f.relative_to(ROOT)}: {left}"


def test_committed_non_json_recordings_are_scrubbed():
    # every recording that is not JSON (XML, HTML, logs, line protocols...) under a fixtures/ directory
    files = [f for f in (ROOT / "tests").rglob("fixtures/**/*")
             if f.is_file() and f.suffix not in (".json", ".py", ".pyc") and "__pycache__" not in f.parts]
    for f in files:
        try:
            left = scrub_fixture.text_problems(f.read_bytes().decode("utf-8"))
        except UnicodeDecodeError:
            left = ["binary file: not allowed as a fixture (fails closed)"]
        assert not left, f"{f.relative_to(ROOT)}: {left}"


@pytest.mark.parametrize("text", [
    "password: hunter2hunter2\n",
    "GET / HTTP/1.1\nAuthorization: Bearer abcdef0123456789abcdef\n",
    "<api_key>abcdefabcdef</api_key>",
    "token=\"abcdefabcdef12345678\"",
])
def test_text_scrubber_flags_and_refuses(text):
    assert scrub_fixture.text_problems(text)
    with pytest.raises(scrub_fixture.Unscrubbed):
        scrub_fixture.scrub_text(text)


def test_text_scrubber_replaces_known_patterns():
    out = scrub_fixture.scrub_text("up 8.8.8.8 bob@corp.realdomain.com\nok 8.8.8.8\n")
    assert out == "up 192.0.2.1 user1@example.com\nok 192.0.2.1\n"
    assert scrub_fixture.text_problems(out) == []


def test_scrubber_cli_handles_text_and_refuses_binary(tmp_path):
    t = tmp_path / "in.txt"
    t.write_text("host 8.8.8.8\n")
    cli = [sys.executable, str(ROOT / "scripts/scrub-fixture.py")]
    r = subprocess.run(cli + [str(t)], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == "host 192.0.2.1\n"
    b = tmp_path / "in.bin"
    b.write_bytes(b"\xff\xfe\x00")
    r = subprocess.run(cli + [str(b)], capture_output=True, text=True)
    assert r.returncode == 1 and r.stdout == ""
    r = subprocess.run(cli + ["--check", str(b)], capture_output=True, text=True)
    assert r.returncode == 1


def test_scrubber_replaces_known_patterns_stably():
    data = {"a": "node 8.8.8.8 at corp.realdomain.com", "b": ["8.8.8.8", "bob@corp.realdomain.com", "AA:BB:CC:DD:EE:FF"]}
    out = scrub_fixture.scrub(data)
    assert out["a"] == "node 192.0.2.1 at host1.example.net"
    assert out["b"] == ["192.0.2.1", "user1@example.com", "02:00:00:00:00:01"]
    assert scrub_fixture.problems(out) == []


@pytest.mark.parametrize("data", [
    {"password": "hunter2hunter2"},
    {"note": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk"},
    {"note": "Authorization: Bearer abcdef0123456789abcdef"},
    {"id": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8"},
    {"k": "-----BEGIN RSA PRIVATE KEY-----"},
])
def test_scrubber_fails_closed_on_secrets(data):
    with pytest.raises(scrub_fixture.Unscrubbed):
        scrub_fixture.scrub(data)


def test_scrubber_cli_prints_nothing_when_it_refuses(tmp_path):
    f = tmp_path / "in.json"
    f.write_text('{"token": "abcdefabcdef12345678"}')
    r = subprocess.run([sys.executable, str(ROOT / "scripts/scrub-fixture.py"), str(f)], capture_output=True, text=True)
    assert r.returncode == 1 and r.stdout == "" and "refused" in r.stderr


# --- llms.txt ---------------------------------------------------------------------------------------------------

def test_llms_txt_is_current():
    gen = _load("gen_llms_txt", "gen-llms-txt.py")
    assert (ROOT / "llms.txt").read_text(encoding="utf-8") == gen.build(), "run scripts/plugin-check --write-docs (or scripts/gen-llms-txt.py)"


def test_llms_txt_lists_every_plugin_page_and_is_well_formed():
    text = (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert text.startswith("# ttywall\n\n> ")
    for page in (ROOT / "docs/plugins").glob("*.md"):
        assert f"docs/plugins/{page.name})" in text, f"llms.txt misses {page.name}: run scripts/plugin-check --write-docs"


def test_scrubber_findings_name_the_place_not_the_value():
    left = scrub_fixture.problems({"a": [{"password": "hunter2hunter2", "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"}]})
    assert left and not any("hunter2" in x or "eyJ" in x for x in left)
    assert any("$.a[0].password" in x for x in left)
