"""Embedded SSH server (asyncssh): public-key auth only, two viewer modes.

* pty mode: a session with a pty request and a shell. Plain ANSI for humans.
* framed mode: subsystem ``ttywall`` speaking the frames of ``wire.py``.

Everything else (exec, other subsystems, SFTP/SCP, forwarding) is refused.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import asyncssh

from ttywall.config import Config
from ttywall.core.state import Store
from ttywall.render.term import profile_for_term
from ttywall.transport import wire
from ttywall.transport.viewers import Viewer, ViewerRegistry

log = logging.getLogger(__name__)

SUBSYSTEM = "ttywall"
HELLO_TIMEOUT = 5.0
HEARTBEAT_INTERVAL = 2.0
WRITE_BUFFER_LIMIT = 256 * 1024
MAX_DIM = 1000
DATA_CHUNK = 64 * 1024

_FALLBACK_DETACH = b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[2J\x1b[H"


def _detach_sequence(profile: Any) -> bytes:
    try:
        from ttywall.render.diff import detach_sequence

        return detach_sequence(profile)
    except Exception:
        return _FALLBACK_DETACH


def key_fingerprint(text: str) -> str:
    return asyncssh.import_public_key(text).get_fingerprint()


def build_key_map(config: Config) -> dict[str, str]:
    """Map public-key fingerprint -> display id (first display wins on duplicates)."""
    out: dict[str, str] = {}
    for did, d in config.displays.items():
        try:
            fp = key_fingerprint(d.public_key)
        except Exception as e:
            log.error("display %s: unusable public_key (%s)", did, type(e).__name__)
            continue
        if fp in out:
            log.error("display %s: public_key duplicates display %s; ignored", did, out[fp])
            continue
        out[fp] = did
    return out


class _Server(asyncssh.SSHServer):
    def __init__(self, ctx: "_Context") -> None:
        self.ctx = ctx
        self.display_id: str | None = None
        self.conn: asyncssh.SSHServerConnection | None = None

    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        self.conn = conn

    def begin_auth(self, username: str) -> bool:
        return True  # auth always required

    def public_key_auth_supported(self) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return False

    def kbdint_auth_supported(self) -> bool:
        return False

    def host_based_auth_supported(self) -> bool:
        return False

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        did = self.ctx.keys.get(key.get_fingerprint())
        self.display_id = did
        return did is not None

    # forwarding of any kind is refused
    def connection_requested(self, dest_host: str, dest_port: int, orig_host: str, orig_port: int) -> bool:
        return False

    def server_requested(self, listen_host: str, listen_port: int) -> bool:
        return False

    def unix_connection_requested(self, dest_path: str) -> bool:
        return False

    def unix_server_requested(self, listen_path: str) -> bool:
        return False

    def tun_requested(self, *a: Any) -> bool:
        return False

    def tap_requested(self, *a: Any) -> bool:
        return False

    def session_requested(self) -> asyncssh.SSHServerSession | bool:
        if self.display_id is None:
            return False
        return _Session(self.ctx, self.display_id)


class SshContext:
    """Shared state of all SSH connections (config, key map, registry, store)."""

    def __init__(self, config: Config, registry: ViewerRegistry, store: Store) -> None:
        self.config = config
        self.registry = registry
        self.store = store
        self.keys = build_key_map(config)

    def reconfigure(self, config: Config) -> None:
        """Reloaded displays/keys apply to new logins; listen address and host
        key need a restart."""
        self.config = config
        self.keys = build_key_map(config)


_Context = SshContext


class _Session(asyncssh.SSHServerSession):
    """One SSH session channel: pty viewer, framed viewer, or refused."""

    def __init__(self, ctx: _Context, display_id: str) -> None:
        self.ctx = ctx
        self.display_id = display_id
        self.chan: asyncssh.SSHServerChannel | None = None
        self.pty: tuple[str, int, int] | None = None
        self.mode: str | None = None  # "pty" | "framed"
        self.viewer: Viewer | None = None
        self.decoder = wire.FrameDecoder()
        self._tasks: list[asyncio.Task[None]] = []
        self._closed = False
        self._esc = ""  # pending escape-sequence state for key parsing

    # ---- asyncssh callbacks ---------------------------------------------------------

    def connection_made(self, chan: asyncssh.SSHServerChannel) -> None:
        self.chan = chan

    def pty_requested(self, term_type: str, term_size: tuple[int, int, int, int], term_modes: Any) -> bool:
        cols, rows = term_size[0], term_size[1]
        if not (1 <= cols <= MAX_DIM and 1 <= rows <= MAX_DIM):
            cols, rows = 80, 24
        self.pty = (term_type, cols, rows)
        return True

    def shell_requested(self) -> bool:
        if self.pty is None or self.mode is not None:
            return False
        self.mode = "pty"
        return True

    def exec_requested(self, command: str) -> bool:
        return False

    def subsystem_requested(self, subsystem: str) -> bool:
        if subsystem != SUBSYSTEM or self.mode is not None or self.pty is not None:
            return False
        self.mode = "framed"
        return True

    def session_started(self) -> None:
        if self.mode == "pty":
            self._start_pty()
        elif self.mode == "framed":
            self._tasks.append(asyncio.ensure_future(self._hello_timeout()))

    def terminal_size_changed(self, width: int, height: int, pixwidth: int, pixheight: int) -> None:
        if self.mode == "pty" and self.viewer is not None:
            if 1 <= width <= MAX_DIM and 1 <= height <= MAX_DIM:
                self.ctx.registry.resize(self.viewer, width, height)

    def data_received(self, data: Any, datatype: Any) -> None:
        if not isinstance(data, (bytes, bytearray)):
            return
        if self.mode == "pty":
            self._keys(bytes(data))
        elif self.mode == "framed":
            try:
                for ftype, payload in self.decoder.feed(bytes(data)):
                    self._frame(ftype, payload)
            except wire.WireError as e:
                log.warning("display %s: wire error: %s", self.display_id, e)
                self._drop()

    def eof_received(self) -> bool:
        self._drop()
        return False

    def connection_lost(self, exc: Exception | None) -> None:
        self._cleanup()

    # ---- output ---------------------------------------------------------------------------

    def _write(self, data: bytes) -> None:
        chan = self.chan
        if chan is None or self._closed or chan.is_closing():
            return
        if chan.get_write_buffer_size() > WRITE_BUFFER_LIMIT:
            log.warning("display %s: write buffer over limit, dropping viewer", self.display_id)
            self._drop()
            return
        chan.write(data)

    def _send_raw(self, data: bytes) -> None:
        self._write(data)

    def _send_data_frames(self, data: bytes) -> None:
        for i in range(0, len(data), DATA_CHUNK):
            self._write(wire.encode_frame("D", data[i : i + DATA_CHUNK]))

    def _send_control(self, obj: dict) -> None:
        self._write(wire.encode_json("C", obj))

    # ---- lifecycle --------------------------------------------------------------------------

    def _cleanup(self) -> None:
        self._closed = True
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if self.viewer is not None:
            self.ctx.registry.remove(self.viewer)
            self.viewer = None

    def _drop(self) -> None:
        """Close the session (viewer removed; the client reconnects on its own)."""
        if self._closed and self.chan is None:
            return
        chan = self.chan
        self._cleanup()
        if chan is not None:
            chan.close()

    def _replaced(self) -> None:
        """Registry callback: a newer session of the same display took over."""
        if self.mode == "pty" and self.viewer is not None and self.chan and not self.chan.is_closing():
            try:
                self.chan.write(_detach_sequence(self.viewer.profile))
            except Exception:
                pass
        self.viewer = None  # already removed from the registry by add()
        self._drop()

    def _attach(self, cols: int, rows: int, term: str, framed: bool) -> bool:
        v = Viewer(
            display_id=self.display_id,
            cols=cols,
            rows=rows,
            profile=profile_for_term(term),
            page="",
            send=self._send_data_frames if framed else self._send_raw,
            send_control=self._send_control if framed else None,
            connected_since=time.time(),
            framed=framed,
            close=self._replaced,
        )
        if not self.ctx.registry.add(v):
            return False
        self.viewer = v
        return True

    # ---- pty mode -----------------------------------------------------------------------------

    def _start_pty(self) -> None:
        assert self.pty is not None
        term, cols, rows = self.pty
        if not self._attach(cols, rows, term, framed=False):
            assert self.chan is not None
            self.chan.write(b"too many viewers\r\n")
            self.chan.exit(1)
            return

    def _keys(self, data: bytes) -> None:
        reg = self.ctx.registry
        v = self.viewer
        if v is None:
            return
        for b in data:
            # skip escape sequences wholesale so arrow keys etc. never act as digits
            if self._esc:
                if self._esc == "\x1b":
                    self._esc = "\x1b[" if b == 0x5B else ("\x1b]" if b == 0x5D else ("\x1bO" if b == 0x4F else ""))
                elif self._esc == "\x1bO":
                    self._esc = ""
                elif self._esc == "\x1b[":
                    if 0x40 <= b <= 0x7E:
                        self._esc = ""
                else:  # OSC: ends at BEL or ESC
                    if b in (0x07, 0x1B):
                        self._esc = ""
                continue
            if b == 0x1B:
                self._esc = "\x1b"
                continue
            ch = chr(b)
            if ch in "qQ":
                self._quit()
                return
            if ch in "123456789":
                reg.select_page_index(v, int(ch) - 1)
            elif ch == "n":
                reg.next_page(v)
            elif ch == "a":
                self.ctx.store.ack_all()
            # everything else is ignored

    def _quit(self) -> None:
        chan = self.chan
        if chan is not None and not chan.is_closing() and self.viewer is not None:
            chan.write(_detach_sequence(self.viewer.profile))
        self._cleanup()
        if chan is not None:
            chan.exit(0)

    # ---- framed mode ---------------------------------------------------------------------------

    async def _hello_timeout(self) -> None:
        await asyncio.sleep(HELLO_TIMEOUT)
        if self.viewer is None and not self._closed:
            log.warning("display %s: no hello within %.0fs", self.display_id, HELLO_TIMEOUT)
            self._drop()

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            self._write(wire.encode_json("H", {"t": time.time()}))

    def _frame(self, ftype: bytes, payload: bytes) -> None:
        reg = self.ctx.registry
        if ftype == b"J":
            hello = wire.parse_json(payload)
            cols, rows = hello.get("cols"), hello.get("rows")
            if hello.get("proto") != 1:
                raise wire.WireError("unsupported protocol version")
            if not (isinstance(cols, int) and isinstance(rows, int) and 1 <= cols <= MAX_DIM and 1 <= rows <= MAX_DIM):
                raise wire.WireError("bad size in hello")
            term = hello.get("term")
            if self.viewer is not None:
                reg.resize(self.viewer, cols, rows)
                return
            if not self._attach(cols, rows, term if isinstance(term, str) else "", framed=True):
                log.warning("display %s: refused, too many viewers", self.display_id)
                self._drop()
                return
            self._tasks.append(asyncio.ensure_future(self._heartbeat()))
        elif self.viewer is None:
            raise wire.WireError("first frame must be J")
        elif ftype == b"S":
            reg.set_status(self.viewer, wire.parse_json(payload))
        elif ftype == b"R":
            reg.request_repaint(self.viewer)
        # D, H, C from the client are ignored


async def start_ssh_server(
    config: Config, registry: ViewerRegistry, store: Store, ctx: SshContext | None = None
) -> asyncssh.SSHAcceptor:
    ctx = ctx or SshContext(config, registry, store)
    if config.host_key_file:
        host_keys: list[Any] = [config.host_key_file]
    else:
        log.warning("no host_key_file configured: using an ephemeral host key (development only)")
        host_keys = [asyncssh.generate_private_key("ssh-ed25519")]
    return await asyncssh.create_server(
        lambda: _Server(ctx),
        config.ssh_host,
        config.ssh_port,
        server_host_keys=host_keys,
        encoding=None,
        agent_forwarding=False,
        x11_forwarding=False,
        allow_scp=False,
        sftp_factory=None,
        process_factory=None,
        session_factory=None,
        login_timeout=20,
        keepalive_interval=15,
        keepalive_count_max=3,
        line_editor=False,
    )
