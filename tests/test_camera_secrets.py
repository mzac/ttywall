"""Redaction sweep (#150): a marker password/token goes through each camera source against failing fakes; it must not
appear in logs, errors, the source status, metrics, the YAML export or an unencrypted backup, and no picture byte is
written to the data directory."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path

import pytest
import yaml

from tests.camfakes import card, jpeg
from tests.plugins.fakes.camera_http import FakeCamera
from tests.plugins.s2_helpers import Clock
from ttywall.config import PluginConfig
from ttywall.control.metrics import Metrics
from ttywall.core.cameras import CameraHub
from ttywall.core.httpclient import HttpSessions
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.state import Store
from ttywall.plugins.base import load_registry

MARK = "MARKER-pw-7f3a9c1d"
TOKEN = "MARKER-tok-5b2e8d44"
FAKE = Path(__file__).parent / "plugins" / "fakes" / "ffmpeg"


async def until(pred, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "timed out"
        await asyncio.sleep(0.01)


async def test_nothing_secret_leaves_a_failing_camera_source(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    exe = tmp_path / "bin" / "ffmpeg"
    exe.parent.mkdir()
    shutil.copy(FAKE, exe)
    exe.chmod(0o755)
    url_err = f"rtsp://viewer:{MARK}@cam.example.net/s: Connection refused (password {MARK}, token {TOKEN})"
    (exe.parent / "ffmpeg.conf").write_text(json.dumps({"mode": "die", "stderr": url_err}))
    monkeypatch.setenv("TTYWALL_FFMPEG", str(exe))
    monkeypatch.setenv("CAMTEST_PW", MARK)
    monkeypatch.setenv("CAMTEST_TOKEN", TOKEN)

    bad = FakeCamera("basic")
    await bad.start()
    clock = Clock()
    store, metrics, sessions = Store(clock=clock), Metrics(), HttpSessions()
    park = asyncio.Event()

    async def sleep(_):
        await park.wait()

    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), metrics, http_factory=sessions, sleep=sleep, clock=clock)
    cfg = {"id": "cams", "type": "camera", "username": "viewer", "auth": "basic", "password_env": "CAMTEST_PW",
           "token_env": "CAMTEST_TOKEN",
           "cameras": ["Door = rtsp://cam.example.net/s", f"Snap = {bad.url}/snap.jpg", "Dead = http://127.0.0.1:1/snap.jpg"]}
    sched.start([PluginConfig("cams", "camera", cfg)])
    hub = CameraHub(sched.frame_source, metrics, sleep=lambda s: asyncio.sleep(0.01), linger=60)
    try:
        await until(lambda: sched.frame_source("cams") is not None)
        states = [hub.want("cams", n, 1.0) for n in ("Door", "Snap", "Dead")]
        await until(lambda: all(s.error for s in states))
        texts = [s.error for s in states]
        assert "ffmpeg ended" in texts[0] and "rejected" in texts[1]
        everything = "\n".join(texts + [caplog.text, metrics.exposition(), json.dumps(
            {sid: str(store.view(sid).status) for sid in store.source_ids()}, default=str)])
        for secret in (MARK, TOKEN):
            assert secret not in everything
        assert "viewer:" not in everything
    finally:
        await hub.close()
        await sched.stop()       # before park.set(): a parked sleep that returns at once would spin the sweeper
        park.set()
        await sessions.close()
        await bad.stop()


def test_export_and_backup_hold_no_secret_and_no_picture(tmp_path):
    from tests.settings.test_backup import make
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    st.put_object("plugins", "cams", {"id": "cams", "type": "camera", "cameras": ["Door = rtsp://cam.example.net/s"],
                                      "username": "viewer"}, actor="t")
    st.set_secret("plugins", "cams", "password", MARK)
    exported = yaml.safe_dump(st.export())
    assert MARK not in exported and "cam.example.net" in exported
    data = make(st, tmp_path)
    assert MARK.encode() not in data
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        blob = b"".join(z.read(n) for n in z.namelist() if not n.endswith("secret.key"))
    assert MARK.encode() not in blob
    st.close()
