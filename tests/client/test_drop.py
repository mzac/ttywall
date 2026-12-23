"""The client started as root leaves root behind before it touches the state directory (#877)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

CLIENT = Path(__file__).resolve().parents[2] / "client" / "ttywall-tty"
KEY = "ttw_" + "0" * 8 + "_" + "A" * 43


def _fake(tt, monkeypatch, *, euid: int, owner: int, known: bool = True) -> list:
    calls: list = []
    monkeypatch.setattr(tt.os, "geteuid", lambda: euid)
    monkeypatch.setattr(tt.os, "stat", lambda p: SimpleNamespace(st_uid=owner, st_gid=owner + 1))

    def getpwuid(uid):
        if not known:
            raise KeyError(uid)
        return SimpleNamespace(pw_name="ttywall", pw_gid=owner + 2)

    monkeypatch.setattr(tt.pwd, "getpwuid", getpwuid)
    for name in ("initgroups", "setgroups", "setgid", "setuid"):
        monkeypatch.setattr(tt.os, name, lambda *a, _n=name: calls.append((_n, *a)))
    return calls


def test_drop_to_the_owner_of_the_state_directory(tt, monkeypatch):
    calls = _fake(tt, monkeypatch, euid=0, owner=990)
    tt.drop_to_state_owner("/var/lib/ttywall")
    assert calls == [("initgroups", "ttywall", 992), ("setgid", 992), ("setuid", 990)]  # setuid last


def test_drop_to_an_owner_without_an_account(tt, monkeypatch):
    calls = _fake(tt, monkeypatch, euid=0, owner=990, known=False)
    tt.drop_to_state_owner("/var/lib/ttywall")
    assert calls == [("setgroups", []), ("setgid", 991), ("setuid", 990)]


@pytest.mark.parametrize("euid,owner", [(1000, 990), (0, 0)])
def test_no_drop_when_not_root_or_the_directory_is_roots(tt, monkeypatch, euid, owner):
    calls = _fake(tt, monkeypatch, euid=euid, owner=owner)
    tt.drop_to_state_owner("/var/lib/ttywall")
    assert calls == []


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root")
@pytest.mark.parametrize("command", [["--store-key", "-"], ["--forget-key"]])
def test_as_root_nothing_in_the_state_directory_is_followed_as_root(command):
    base = Path(tempfile.mkdtemp(prefix="ttywall-drop-"))  # not pytest's tmp_path: the other user must get in
    try:
        base.chmod(0o755)
        victim = base / "victim"
        victim.write_text("keep")  # root's, 0644 in a root directory
        state = base / "state"
        state.mkdir(mode=0o700)
        (state / "credentials.json.tmp").symlink_to(victim)
        os.chown(state, 65534, 65534)
        client = base / "ttywall-tty"
        shutil.copy(CLIENT, client)
        client.chmod(0o755)
        r = subprocess.run([sys.executable, str(client), "--state-dir", str(state), "--server", "https://192.0.2.10:8443",
                            "--config", str(base / "none"), *command], input=KEY, capture_output=True, text=True, timeout=30)
        assert r.returncode != 0 and victim.read_text() == "keep"
        (state / "credentials.json.tmp").unlink()
        r = subprocess.run([sys.executable, str(client), "--state-dir", str(state), "--server", "https://192.0.2.10:8443",
                            "--config", str(base / "none"), *command], input=KEY, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        assert (state / "credentials.json").stat().st_uid == 65534
    finally:
        shutil.rmtree(base)
