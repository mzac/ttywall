"""Optional SSH pty viewer (asyncssh), OFF by default: public-key auth only, pty sessions only.

``ssh -t -p 2222 view@host`` shows the dashboard to a person. The keys that may log in are the *viewer keys* of
the settings database (``viewer_keys``); the login name is ignored. Everything else (exec, any subsystem,
SFTP/SCP, forwarding, a shell without a pty) is refused. Displays do not use SSH: they speak the WebSocket
protocol of ``transport/displayws.py``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import warnings
from typing import Any, Callable

with warnings.catch_warnings():
    # asyncssh registers DSA keys at import time and cryptography warns about each of them (about 8 lines on every
    # start). ttywall never offers or accepts DSA: host keys are Ed25519 and viewer keys are checked by type.
    warnings.filterwarnings("ignore", message=r"DSA is deprecated")
    import asyncssh

from ttywall.config import Config
from ttywall.core import keyboard
from ttywall.core.state import Store
from ttywall.render.term import profile_for_term
from ttywall.transport.viewers import VIEWER_PREFIX, Viewer, ViewerRegistry

log = logging.getLogger(__name__)

ESC_WAIT = 0.05  # seconds after a lone ESC until it counts as the Esc key
WRITE_BUFFER_LIMIT = 256 * 1024
MAX_DIM = 1000

_FALLBACK_DETACH = b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[2J\x1b[H"


def _detach_sequence(profile: Any) -> bytes:
    try:
        from ttywall.render.diff import detach_sequence

        return detach_sequence(profile)
    except Exception:
        return _FALLBACK_DETACH


def key_fingerprint(text: str) -> str:
    return asyncssh.import_public_key(text).get_fingerprint()


def viewer_keys(db: Any) -> dict[str, str]:
    """Public-key fingerprint -> viewer key name, from the ``viewer_keys`` table (unusable rows are skipped)."""
    out: dict[str, str] = {}
    for r in db.query("SELECT name, public_key FROM viewer_keys ORDER BY id"):
        try:
            fp = key_fingerprint(r["public_key"])
        except Exception as e:  # noqa: BLE001
            log.error("viewer key %s: unusable public key (%s)", r["name"], type(e).__name__)
            continue
        out.setdefault(fp, r["name"])
    return out


def viewer_modes(db: Any) -> dict[str, str]:
    """Viewer key name -> keyboard mode (off = view only, navigate, operate). Unknown values count as ``off``."""
    out: dict[str, str] = {}
    for r in db.query("SELECT name, keyboard FROM viewer_keys"):
        out[r["name"]] = r["keyboard"] if r["keyboard"] in keyboard.MODES else keyboard.OFF
    return out


def close_removed_viewers(registry: Any, db: Any) -> list[str]:
    """End the attached SSH sessions whose viewer key is no longer in the database (deleted by another process,
    e.g. the ``ttywall config`` CLI). Returns the closed viewer ids. Reads only the names (no key parsing, so an
    unusable key row is not logged on every look) and skips the database while no pty viewer is attached."""
    attached = [v.display_id for v in registry.viewers() if v.display_id.startswith(VIEWER_PREFIX)]
    if not attached:
        return []
    names = {r["name"] for r in db.query("SELECT name FROM viewer_keys")}
    gone = [d for d in attached if d[len(VIEWER_PREFIX):] not in names]
    for d in gone:
        registry.close_viewer(d)
    return gone


class _Server(asyncssh.SSHServer):
    def __init__(self, ctx: "_Context") -> None:
        self.ctx = ctx
        self.viewer_name: str | None = None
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
        name = self.ctx.keys().get(key.get_fingerprint())
        self.viewer_name = name
        return name is not None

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
        if self.viewer_name is None:
            return False
        return _Session(self.ctx, VIEWER_PREFIX + self.viewer_name)


class SshContext:
    """Shared state of all SSH connections: the registry, the store, and where the viewer keys come from
    (a callable, asked at every login, so a key added or removed applies at once)."""

    def __init__(self, config: Config, registry: ViewerRegistry, store: Store,
                 keys: Callable[[], dict[str, str]] | None = None,
                 modes: Callable[[], dict[str, str]] | None = None) -> None:
        self.config = config
        self.registry = registry
        registry.viewer_modes = lambda: self.modes()
        self.store = store
        self.keys: Callable[[], dict[str, str]] = keys or (lambda: {})
        # key name -> keyboard mode, asked at every key press so a change applies at once; a key without an entry
        # is view only
        self.modes: Callable[[], dict[str, str]] = modes or (lambda: {})

    def reconfigure(self, config: Config) -> None:
        """Listen address and host key need a restart."""
        self.config = config


_Context = SshContext


class _Session(asyncssh.SSHServerSession):
    """One SSH session channel: a pty viewer, or refused."""

    def __init__(self, ctx: _Context, display_id: str) -> None:
        self.ctx = ctx
        self.display_id = display_id
        self.chan: asyncssh.SSHServerChannel | None = None
        self.pty: tuple[str, int, int] | None = None
        self.mode: str | None = None  # "pty"
        self.viewer: Viewer | None = None
        self._closed = False
        self.parser = keyboard.KeyParser()
        self._esc_timer: asyncio.TimerHandle | None = None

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
        return False  # the framed subsystem of protocol 1 is gone: displays use the WebSocket

    def session_started(self) -> None:
        if self.mode == "pty":
            self._start_pty()

    def terminal_size_changed(self, width: int, height: int, pixwidth: int, pixheight: int) -> None:
        if self.mode == "pty" and self.viewer is not None:
            if 1 <= width <= MAX_DIM and 1 <= height <= MAX_DIM:
                self.ctx.registry.resize(self.viewer, width, height)

    def data_received(self, data: Any, datatype: Any) -> None:
        if isinstance(data, (bytes, bytearray)) and self.mode == "pty":
            self._keys(bytes(data))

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
            log.warning("viewer %s: write buffer over limit, dropping", self.display_id)
            self._drop()
            return
        chan.write(data)

    # ---- lifecycle --------------------------------------------------------------------------

    def _cleanup(self) -> None:
        self._closed = True
        if self._esc_timer is not None:
            self._esc_timer.cancel()
            self._esc_timer = None
        if self.viewer is not None:
            self.ctx.registry.remove(self.viewer)
            self.viewer = None

    def _drop(self) -> None:
        """Close the session (viewer removed)."""
        if self._closed and self.chan is None:
            return
        chan = self.chan
        self._cleanup()
        if chan is not None:
            chan.close()

    def _replaced(self) -> None:
        """Registry callback: a newer session of the same viewer took over."""
        if self.viewer is not None and self.chan and not self.chan.is_closing():
            try:
                self.chan.write(_detach_sequence(self.viewer.profile))
            except Exception:  # noqa: BLE001
                pass
        self.viewer = None  # already removed from the registry by add()
        self._drop()

    def _attach(self, cols: int, rows: int, term: str) -> bool:
        v = Viewer(
            display_id=self.display_id,
            cols=cols,
            rows=rows,
            profile=profile_for_term(term),
            page="",
            send=self._write,
            send_control=None,
            caps=("keys",),  # the key session (core/keyboard.py, transport/keysession.py) serves this viewer too (#266)
            connected_since=time.time(),
            framed=False,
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
        if not self._attach(cols, rows, term):
            assert self.chan is not None
            self.chan.write(b"too many viewers\r\n")
            self.chan.exit(1)
            return

    def _keys(self, data: bytes) -> None:
        """Bytes from the terminal -> key names (the display client's table) -> the registry's key session, which
        acts by the viewer key's mode: the same as a display keyboard in that mode. ``q`` and Ctrl-C quit; mode ``off`` is
        view only."""
        if self.viewer is None:
            return
        if b"\x03" in data:  # Ctrl-C quits like q, in every mode (the pty is raw: no signal reaches us)
            self._quit()
            return
        if self._esc_timer is not None:
            self._esc_timer.cancel()
            self._esc_timer = None
        names = self.parser.feed(data)
        if self.parser.pending:
            self._esc_timer = asyncio.get_running_loop().call_later(ESC_WAIT, self._esc_due)
        self._dispatch(names)

    def _esc_due(self) -> None:
        self._esc_timer = None
        self._dispatch(self.parser.timeout())

    def _dispatch(self, names: list[str]) -> None:
        if not names:
            return
        reg = self.ctx.registry
        # the key's mode may have changed since the last key: the session follows it at once (read once per chunk of
        # input, not per key, so a large paste does not query the settings database thousands of times)
        mode = self.ctx.modes().get(self.display_id[len(VIEWER_PREFIX):], keyboard.OFF)
        if mode not in keyboard.MODES:
            mode = keyboard.OFF
        for name in names:
            v = self.viewer
            if v is None:
                return
            if name in ("q", "Q"):
                self._quit()
                return
            if (v.keys.cfg.mode if v.keys is not None else keyboard.OFF) != mode:
                reg.keyboard.attach(v)
            if v.keys is not None:
                reg.keyboard.on_key(v, name)

    def _quit(self) -> None:
        chan = self.chan
        if chan is not None and not chan.is_closing() and self.viewer is not None:
            chan.write(_detach_sequence(self.viewer.profile))
        self._cleanup()
        if chan is not None:
            chan.exit(0)


async def start_ssh_server(
    config: Config, registry: ViewerRegistry, store: Store, ctx: SshContext | None = None,
    host_key_file: str | None = None,
) -> asyncssh.SSHAcceptor:
    ctx = ctx or SshContext(config, registry, store)
    host_key_file = host_key_file or config.host_key_file
    if host_key_file:
        host_keys: list[Any] = [host_key_file]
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
