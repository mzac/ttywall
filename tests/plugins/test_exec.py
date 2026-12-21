"""exec plugin against small scripts (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import textwrap
from pathlib import Path

import jsonschema
import pytest

from tests.plugins.fakes.snapshot_http import GOOD, FakeSnapshotHttp
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _snapshot as S
from ttywall.plugins.base import validate_options
from ttywall.plugins.exec import ExecPlugin
from ttywall.plugins.http_snapshot import HttpSnapshotPlugin

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "synthetic-snap-token-0001"


# ---- exec --------------------------------------------------------------------------------------------------------


@pytest.fixture
def allow(monkeypatch):
    monkeypatch.setenv("TTYWALL_ALLOW_EXEC", "1")


def script(dev_tmp: Path, body: str, name: str = "cmd.py") -> list[str]:
    p = dev_tmp / name
    p.write_text(textwrap.dedent(body))
    return [sys.executable, str(p)]


def runner(cmd, **cfg) -> Harness:
    return Harness(ExecPlugin(), {"command": cmd, **cfg}, cfg.pop("secrets", None), interval=0.2)


SNAP = {"items": [{"key": "svc/web", "title": "web", "severity": "warn", "detail": "slow"}], "facts": {"n": 1}}


def test_exec_is_off_by_default(monkeypatch):
    monkeypatch.delenv("TTYWALL_ALLOW_EXEC", raising=False)
    assert "TTYWALL_ALLOW_EXEC" in ExecPlugin.web_save_refused()
    # the configuration check does not depend on the environment: a stored source must not stop the server loading
    validate_options(ExecPlugin, {"id": "x", "type": "exec", "command": ["/bin/true"]})
    monkeypatch.setenv("TTYWALL_ALLOW_EXEC", "1")
    assert ExecPlugin.web_save_refused() is None


def test_exec_schema(allow):
    jsonschema.Draft202012Validator.check_schema(ExecPlugin.config_schema)
    validate_options(ExecPlugin, {"id": "x", "type": "exec", "command": ["/usr/bin/true", "-a"], "mode": "stream",
                                  "env": ["A=b"], "secret_var": "MY_TOKEN", "token_env": "X_T"})
    for bad in ({"command": []}, {"command": ["/bin/true"], "mode": "x"}, {"command": ["/bin/true"], "env": ["PATH=/x"]},
                {"command": ["/bin/true"], "env": ["no equals"]}, {"command": ["/bin/true"], "secret_var": "LD_PRELOAD"},
                {"command": ["/bin/true"], "env": ["LD_AUDIT=/x"]}, {"command": ["/bin/true"], "env": ["PYTHONINSPECT=1"]},
                {"command": "echo hi"}, {"command": ["/bin/true"], "shell": True}, {}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ExecPlugin, {"id": "x", "type": "exec", **bad})


async def test_exec_refuses_to_run_when_off(dev_tmp, monkeypatch):
    monkeypatch.delenv("TTYWALL_ALLOW_EXEC", raising=False)
    marker = dev_tmp / "ran"
    h = runner(script(dev_tmp, f"open({str(marker)!r}, 'w').close()"))
    with pytest.raises(ValueError, match="TTYWALL_ALLOW_EXEC"):
        await h.plugin.run(h.ctx)
    assert not marker.exists()


async def test_exec_poll_publishes_each_run(allow, dev_tmp):
    h = runner(script(dev_tmp, f"""
        import json, os
        print(json.dumps({SNAP!r}))
        """))
    h.start()
    try:
        await h.until(lambda: len(h.snaps) >= 2)
    finally:
        await h.stop()
    assert h.snaps[0].items[0].severity is Severity.WARN and h.snaps[0].facts["n"] == 1


async def test_exec_problem_clears(allow, dev_tmp):
    state = dev_tmp / "state"
    h = runner(script(dev_tmp, f"""
        import json, os
        p = {str(state)!r}
        sev = "ok" if os.path.exists(p) else "crit"
        open(p, "w").close()
        print(json.dumps({{"items": [{{"key": "a/b", "severity": sev}}]}}))
        """))
    h.start()
    try:
        await h.until(lambda: len(h.snaps) >= 2)
    finally:
        await h.stop()
    assert [s.items[0].severity for s in h.snaps[:2]] == [Severity.CRIT, Severity.OK]


async def test_exec_stream_mode_and_exit_is_an_error(allow, dev_tmp):
    h = runner(script(dev_tmp, """
        import json, time
        for n in range(3):
            print(json.dumps({"facts": {"n": n}}), flush=True)
        """), mode="stream")
    with pytest.raises(ConnectionError, match="exited with status 0"):
        await h.plugin.run(h.ctx)
    assert [s.facts["n"] for s in h.snaps] == [0, 1, 2]


async def test_exec_stream_stale_after_restarts_a_silent_command(allow, dev_tmp):
    h = runner(script(dev_tmp, """
        import json, time
        print(json.dumps({"facts": {"n": 1}}), flush=True)
        for _ in range(3):
            time.sleep(0.2)
            print("", flush=True)
        time.sleep(30)
        """), mode="stream", stale_after=0.5)
    with pytest.raises(TimeoutError, match="stale_after"):
        await h.plugin.run(h.ctx)
    assert [s.facts["n"] for s in h.snaps] == [1]


async def test_exec_failures(allow, dev_tmp):
    for body, why in (("import sys; sys.exit(3)", "status 3"), ("print('not json')", "not JSON"),
                      ("print('{\"items\": [{\"key\": \"a/b\", \"severity\": \"bad\"}]}')", "severity"),
                      ("pass", "no snapshot"), ("print('x' * 2_000_000)", "longer than"),
                      ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", "signal 9")):
        h = runner(script(dev_tmp, body))
        with pytest.raises(Exception, match=why):
            await h.plugin.run(h.ctx)
        assert h.snaps == []
    h = runner([str(dev_tmp / "missing")])
    with pytest.raises(ValueError, match="not found"):
        await h.plugin.run(h.ctx)


async def test_exec_timeout_kills_the_process_group(allow, dev_tmp):
    pidfile = dev_tmp / "child.pid"
    h = runner(script(dev_tmp, f"""
        import subprocess, sys, time
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        open({str(pidfile)!r}, "w").write(str(child.pid))
        time.sleep(60)
        """), timeout=0.8)
    with pytest.raises(TimeoutError, match="did not finish"):
        await h.plugin.run(h.ctx)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        # a zombie child of a killed parent is reaped by init; wait a little
        await asyncio.sleep(0.1)
    else:
        pytest.fail("the child of the command survived")


async def test_exec_child_left_behind_is_killed_and_does_not_hang(allow, dev_tmp):
    pidfile = dev_tmp / "bg.pid"
    h = runner(script(dev_tmp, f"""
        import json, subprocess, sys
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # inherits stdout and stderr
        open({str(pidfile)!r}, "w").write(str(child.pid))
        print(json.dumps({SNAP!r}), flush=True)
        """), timeout=1.0)
    with pytest.raises(TimeoutError):  # stdout stays open while the child lives: the run times out, nothing hangs
        await asyncio.wait_for(h.plugin._once(h.ctx), 10)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.1)
    else:
        pytest.fail("the child the command left behind survived")


async def test_exec_deeply_nested_line(allow, dev_tmp):
    h = runner(script(dev_tmp, "print('[' * 200000 + ']' * 200000)"))
    with pytest.raises(ValueError, match="not JSON"):
        await h.plugin.run(h.ctx)


async def test_exec_stop_kills_a_stream(allow, dev_tmp):
    pidfile = dev_tmp / "pid"
    h = runner(script(dev_tmp, f"""
        import json, os, time
        open({str(pidfile)!r}, "w").write(str(os.getpid()))
        print(json.dumps({{"facts": {{"n": 1}}}}), flush=True)
        time.sleep(60)
        """), mode="stream")
    h.start()
    await h.until(lambda: h.snaps)
    pid = int(pidfile.read_text())
    await h.stop()
    with pytest.raises(ProcessLookupError):
        for _ in range(50):
            os.kill(pid, 0)
            await asyncio.sleep(0.1)


async def test_exec_no_shell_and_clean_environment(allow, dev_tmp, monkeypatch):
    monkeypatch.setenv("SERVER_ONLY_MARKER", "leak")
    out = dev_tmp / "seen.json"
    h = runner(script(dev_tmp, f"""
        import json, os, sys
        json.dump({{"argv": sys.argv[1:], "env": sorted(os.environ)}}, open({str(out)!r}, "w"))
        print(json.dumps({{}}))
        """) + ["; touch /nonexistent-marker", "$HOME", "a b"], env=["EXTRA=1"])
    h.start()
    try:
        await h.until(lambda: h.snaps)
    finally:
        await h.stop()
    seen = json.loads(out.read_text())
    assert seen["argv"] == ["; touch /nonexistent-marker", "$HOME", "a b"]
    assert "SERVER_ONLY_MARKER" not in seen["env"] and "EXTRA" in seen["env"]


async def test_exec_stderr_is_capped_logged_clean_and_never_shown(allow, dev_tmp, caplog):
    caplog.set_level(logging.DEBUG)
    h = runner(script(dev_tmp, """
        import sys
        sys.stderr.write("\\x1b[31mboom\\x1b[0m " + "e" * 100000)
        sys.exit(2)
        """))
    with pytest.raises(ConnectionError) as e:
        await h.plugin.run(h.ctx)
    assert "boom" not in str(e.value)
    logged = [r.getMessage() for r in caplog.records if "stderr" in r.getMessage()]
    assert logged and "\x1b" not in logged[0] and len(logged[0]) < 600 and "boom" in logged[0]


async def test_exec_secret_reaches_only_the_named_variable_and_never_leaks(allow, dev_tmp, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "synthetic-exec-secret-0001"
    h = Harness(ExecPlugin(), {"command": script(dev_tmp, """
        import json, os
        print(json.dumps({"facts": {"got": 1 if os.environ.get("MY_TOKEN") else 0}}))
        """), "secret_var": "MY_TOKEN"}, {"token": marker}, interval=0.2)
    h.start()
    try:
        await h.until(lambda: h.snaps)
    finally:
        await h.stop()
    assert h.snaps[0].facts["got"] == 1
    assert marker not in caplog.text + repr(h.snaps) + repr(h.statuses)


async def test_exec_test_button(allow, dev_tmp):
    h = runner(script(dev_tmp, f"import json; print(json.dumps({SNAP!r}))"))
    assert "1 item" in await h.plugin.test(h.ctx)




def test_exec_widget_goldens():
    snap = S.parse_snapshot(GOOD)
    cls = ExecPlugin
    check_golden("exec_table", cls.widgets["table"]({"labels": ["host"]}), view_of(snap))
    check_golden("exec_problems", cls.widgets["problems"]({"max": 5}), view_of(snap))


async def test_exec_stdin_is_closed_and_malformed_output_names_no_value(allow, dev_tmp):
    """Read-only towards ttywall: the command gets nothing on stdin (``violations`` stays empty); a malformed
    answer is refused without quoting it."""
    violations = []
    out = dev_tmp / "stdin.txt"
    h = runner(script(dev_tmp, f"""
        import json, sys
        open({str(out)!r}, "w").write(repr(sys.stdin.read()))
        print(json.dumps({{}}))
        """))
    h.start()
    try:
        await h.until(lambda: h.snaps)
    finally:
        await h.stop()
    if out.read_text() != "''":
        violations.append("stdin")
    assert violations == []
    bad = runner(script(dev_tmp, "print('{\"items\": [{\"key\": \"a/b\", \"severity\": \"SECRET-MARKER\"}]}')", "bad.py"))
    with pytest.raises(ValueError) as e:
        await bad.plugin.run(bad.ctx)
    assert "SECRET-MARKER" not in str(e.value)


async def test_exec_file_gate_by_origin(dev_tmp, monkeypatch):
    monkeypatch.setenv("TTYWALL_ALLOW_EXEC", "file")
    assert "bootstrap file" in ExecPlugin.web_save_refused()
    marker = dev_tmp / "ran"
    h = runner(script(dev_tmp, f"open({str(marker)!r}, 'w').close()"))
    h.ctx.origin = "ui"
    with pytest.raises(ValueError, match="web interface"):
        await h.plugin.run(h.ctx)
    assert not marker.exists()
    from ttywall.plugins.exec import exec_enabled
    assert exec_enabled(origin="file") and not exec_enabled(origin="ui") and not exec_enabled()
