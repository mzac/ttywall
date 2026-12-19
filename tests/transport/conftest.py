from __future__ import annotations

from pathlib import Path

import asyncssh
import pytest

from ttywall.config import Config, build_config
from ttywall.core.state import Store
from ttywall.render.cells import Grid
from ttywall.transport import sshd
from ttywall.transport.viewers import ViewerRegistry

DEV = Path(__file__).resolve().parents[2] / ".dev" / "test-ssh"


def _key(name: str) -> tuple[asyncssh.SSHKey, str]:
    DEV.mkdir(parents=True, exist_ok=True)
    path = DEV / name
    if not path.exists():
        k = asyncssh.generate_private_key("ssh-ed25519")
        k.write_private_key(str(path))
    k = asyncssh.read_private_key(str(path))
    return k, k.export_public_key().decode().strip()


@pytest.fixture(scope="session")
def keys():
    return {n: _key(n) for n in ("d1", "d2", "stranger", "host")}


def fake_render(store, page, cols, rows, profile, phase, info):
    g = Grid(cols, rows)
    for i, ch in enumerate(f"{info.display_id}:{page}:{info.page_index}/{info.page_count}"):
        if i < cols:
            g.set(i, 0, ord(ch), 7, 0, 0)
    return g


def fake_diff(prev, new, profile):
    if prev is not None and prev == new:
        return b""
    return f"[{new.row_text(0).strip()}|{new.cols}x{new.rows}]".encode()


def make_config(keys, port=0, max_viewers=8, host_key=True) -> Config:
    data = {
        "server": {"max_viewers": max_viewers, "ssh": {"listen": "127.0.0.1:0"}},
        "displays": {
            "d1": {"rotate": 0},
            "d2": {},
        },
        "pages": {n: {"boxes": []} for n in ("p1", "p2", "p3")},
    }
    if host_key:
        data["server"]["ssh"]["host_key_file"] = str(DEV / "host")
    cfg = build_config(data)
    cfg.ssh_port = port
    return cfg


class Env:
    def __init__(self, store, cfg, registry, server, ctx=None):
        self.store, self.cfg, self.registry, self.server, self.ctx = store, cfg, registry, server, ctx
        self.port = server.get_port()

    async def connect(self, key: str | None = "d1", **kw):
        opts = dict(known_hosts=None, username="whoever")
        if key is None:
            opts["client_keys"] = None
        else:
            opts["client_keys"] = [KEYS[key][0]]
        opts.update(kw)
        return await asyncssh.connect("127.0.0.1", self.port, **opts)


KEYS: dict = {}


@pytest.fixture
async def env(keys, clock):
    KEYS.clear()
    KEYS.update(keys)
    store = Store(clock=clock)
    cfg = make_config(keys)
    registry = ViewerRegistry(
        store, cfg, render=fake_render, differ=fake_diff, attach=lambda p: b"ATTACH"
    )
    registry.min_pass_interval = 0.01
    keymap = {keys[n][0].get_fingerprint(): n for n in ("d1", "d2")}  # the viewer keys: fingerprint -> name
    modes = {"d1": "operate", "d2": "operate"}  # key name -> keyboard mode; a test changes it in place
    ctx = sshd.SshContext(cfg, registry, store, keys=lambda: keymap, modes=lambda: modes)
    server = await sshd.start_ssh_server(cfg, registry, store, ctx)
    import asyncio

    task = asyncio.ensure_future(registry.run())
    e = Env(store, cfg, registry, server, ctx)
    e.modes = modes
    yield e
    task.cancel()
    server.close()
    await server.wait_closed()
