"""Server-side console rotation (#543): the root step's state file and marker, and ``C {"rotate"}`` on the client."""
from __future__ import annotations

import asyncio
import json
import os

import pytest


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    d = tmp_path / "run"
    d.mkdir()
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(d))
    return d


def settings(tt, tmp_path, rotate=None):
    s = tt.Settings()
    s.state_dir, s.rotate, s.server = str(tmp_path / "state"), rotate, "https://192.0.2.10:8443"
    return s


def test_the_root_step_prefers_the_asked_rotation_and_marks_the_console_turnable(tt, tmp_path, runtime):
    sysfs = tmp_path / "rotate_all"
    sysfs.write_text("0")
    s = settings(tt, tmp_path, rotate=1)
    assert tt.apply_rotate(s, str(sysfs)) == 0 and sysfs.read_text() == "1"
    assert (runtime / "rotate-ready").is_file()
    tt.write_rotate_state(s.state_dir, 0)
    tt.apply_rotate(s, str(sysfs))
    assert sysfs.read_text() == "0"                         # "not turned" from the server wins over client.conf too
    sysfs.unlink()
    tt.apply_rotate(settings(tt, tmp_path / "other"), str(sysfs))       # nothing to set, no fbcon: not supported
    assert not sysfs.exists() and not (runtime / "rotate-ready").exists()


@pytest.mark.parametrize("content", ["4", "-1", "90", "1 2", "", "x"])
def test_the_state_file_counts_only_as_one_of_four_values(tt, tmp_path, content):
    (tmp_path / "rotate").write_text(content)
    assert tt.read_rotate_state(str(tmp_path)) is None


def test_the_root_step_follows_no_link_and_never_blocks(tt, tmp_path, runtime):
    target = tmp_path / "other"
    target.write_text("2")
    (tmp_path / "state").mkdir()
    os.symlink(target, tmp_path / "state" / "rotate")
    assert tt.read_rotate_state(str(tmp_path / "state")) is None
    (tmp_path / "fifo").mkdir()
    os.mkfifo(tmp_path / "fifo" / "rotate")
    assert tt.read_rotate_state(str(tmp_path / "fifo")) is None
    os.symlink(target, runtime / "rotate-ready")            # a planted link is replaced, not written through
    sysfs = tmp_path / "rotate_all"
    sysfs.write_text("0")
    tt.apply_rotate(settings(tt, tmp_path), str(sysfs))
    assert target.read_text() == "2" and not (runtime / "rotate-ready").is_symlink()


class Tty:
    owned, in_fd = True, None

    def size(self):
        return (240, 67)


async def test_client_takes_a_rotation_only_with_the_root_step(tt, tmp_path, runtime, monkeypatch):
    now = [1000.0]
    c = tt.Client(settings(tt, tmp_path), Tty(), clock=lambda: now[0])
    state = tmp_path / "state" / "rotate"

    def caps():
        return json.loads(c.hello()[1:])["caps"]

    assert not c.rotate_supported and "rotate" not in caps()
    await c.handle_control(b'{"rotate": 1}')
    assert not state.exists() and not c.stop.is_set()       # no root step: nothing is stored
    (runtime / "rotate-ready").write_text("")
    assert "rotate" in caps()
    for bad in (b'4', b'-1', b'true', b'"1"', b'1.0', b'null'):
        await c.handle_control(b'{"rotate": ' + bad + b'}')
    assert not state.exists()
    now[0] += 60                                            # past the shortest time between two restarts
    await c.handle_control(b'{"rotate": 0}')                # already so: remembered, no restart
    await asyncio.wait_for(c._rotate_task, 1)
    assert state.read_text() == "0" and not c.stop.is_set()
    await c.handle_control(b'{"rotate": 3}')
    await asyncio.wait_for(c.stop.wait(), 1)
    assert state.read_text() == "3"


async def test_a_young_client_waits_before_it_restarts(tt, tmp_path, runtime):
    (runtime / "rotate-ready").write_text("")
    c = tt.Client(settings(tt, tmp_path), Tty())
    await c.handle_control(b'{"rotate": 2}')
    await asyncio.sleep(0.05)
    assert not c.stop.is_set() and not c._rotate_task.done()
    c._rotate_task.cancel()
