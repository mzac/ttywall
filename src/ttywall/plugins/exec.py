"""exec plugin: run a command that prints snapshots as JSON, one per line on stdout (docs/plugins/exec.md,
docs/snapshot.schema.json). The route for other languages and for what has no API.

This runs commands on the server, so it is **off** unless the administrator sets ``TTYWALL_ALLOW_EXEC=1`` (any source) or ``=file`` (only sources declared in the
bootstrap file) in the server's environment (never in the web interface). The command is an argument list, never a shell; the process gets
an almost empty environment, no stdin, its own process group, a timeout (``poll`` mode) and is killed when the source
stops. stderr is read to a small cap, reduced to printable characters and logged, never shown in the interface.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from typing import Any, Mapping

from ttywall.plugin_api import Context, Plugin
from ttywall.plugins._snapshot import MAX_LINE, WIDGETS, clean_text, parse_snapshot

ENV_ALLOW = "TTYWALL_ALLOW_EXEC"
STDERR_CAP = 4096
STDERR_LOG = 300
DEFAULT_TIMEOUT = 20.0
VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
ENV_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}=")
RESERVED_VARS = {"PATH", "HOME"}
RESERVED_PREFIXES = ("LD_", "PYTHON")


def reserved_var(name: str) -> bool:
    """PATH, HOME, LD_* and PYTHON* cannot be set by the env lines or secret_var."""
    return name in RESERVED_VARS or name.startswith(RESERVED_PREFIXES)


def exec_enabled(env: Mapping[str, str] | None = None, origin: str | None = None) -> bool:
    """``TTYWALL_ALLOW_EXEC=1`` allows every exec source; ``file`` only those declared in the bootstrap file (origin
    ``file``). With ``file`` and no origin given (a web save) the answer is no."""
    v = (os.environ if env is None else env).get(ENV_ALLOW, "").strip().lower()
    if v in ("1", "true", "yes"):
        return True
    return v == "file" and origin == "file"


class ExecPlugin(Plugin):
    api = 1
    name = "exec"
    title = "Command (exec)"
    category = "generic"
    summary = "Run a command of yours that prints snapshot JSON (needs TTYWALL_ALLOW_EXEC=1)."
    keywords = ("script", "shell", "custom", "json", "external", "command")
    default_interval = 60.0
    secrets = {"token": "A secret handed to the command in the environment variable named by 'secret_var' (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["command"],
        "properties": {
            "command": {"type": "array", "minItems": 1, "maxItems": 40, "items": {"type": "string", "minLength": 1, "maxLength": 500},
                        "title": "Command",
                        "description": "Program and arguments, one per line. No shell: nothing is split, expanded or piped. "
                                       "Use an absolute path for the program",
                        "x-ttywall": {"order": 1}},
            "mode": {"enum": ["poll", "stream"], "default": "poll", "title": "Mode",
                     "description": "poll: run the command every interval, it prints its snapshot(s) and exits; "
                                    "stream: keep it running, it prints a snapshot whenever something changes "
                                    "(at least one per 3 intervals, else the source goes stale)",
                     "x-ttywall": {"order": 2}},
            "stale_after": {"type": "number", "minimum": 0, "maximum": 86400, "default": 0, "title": "Stale after (s)",
                            "description": "stream mode: stop and restart the command when it prints nothing for this many "
                                           "seconds (0 = off). An empty line counts as a keep-alive and publishes nothing",
                            "x-ttywall": {"order": 3, "advanced": True}},
            "env": {"type": "array", "maxItems": 20, "items": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]*=.*$"},
                    "title": "Environment", "description": "NAME=value lines added to the (otherwise empty) environment",
                    "x-ttywall": {"order": 4, "advanced": True}},
            "secret_var": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]*$", "title": "Secret variable",
                           "description": "Environment variable that receives the secret 'token'",
                           "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        # not about TTYWALL_ALLOW_EXEC: this check runs on every build of the configuration, and a server started
        # without the variable must still load (the source then fails to start; web saves ask web_save_refused)
        cmd = options.get("command") or []
        if not str(cmd[0]).strip() or "\x00" in "".join(map(str, cmd)):
            return (["command", 0], "the program is empty or contains a NUL character")
        for n, line in enumerate(options.get("env") or []):
            name = str(line).split("=", 1)[0]
            if not ENV_LINE_RE.match(str(line)) or reserved_var(name):
                return (["env", n], "NAME=value with a name of up to 64 letters, digits and '_'; PATH, HOME, LD_* "
                                    "and PYTHON* cannot be set")
        var = options.get("secret_var")
        if var and (reserved_var(str(var)) or not VAR_RE.match(str(var))):
            return (["secret_var"], "a variable name of up to 64 letters, digits and '_'; PATH, HOME, LD_* and "
                                    "PYTHON* cannot be used")
        return None

    @classmethod
    def web_save_refused(cls) -> str | None:
        """Why the web interface may not add or change an exec source here (None: it may)."""
        if exec_enabled():
            return None
        if os.environ.get(ENV_ALLOW, "").strip().lower() == "file":
            return (f"{ENV_ALLOW}=file on this server: exec sources run only when declared in the bootstrap file, "
                    "the web interface cannot add or change one (docs/plugins/exec.md)")
        return (f"exec sources are off on this server: the administrator of the machine sets {ENV_ALLOW}=1 in the "
                "server's environment (docs/plugins/exec.md)")

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None

    # -- the process -------------------------------------------------------------------------------------------

    def _environment(self, ctx: Context) -> dict[str, str]:
        env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/nonexistent", "LANG": "C.UTF-8"}
        for line in ctx.config.get("env") or []:
            k, _, v = str(line).partition("=")
            if not reserved_var(k):
                env[k] = v
        var = ctx.config.get("secret_var")
        if var and not reserved_var(str(var)):
            token = ctx.secret("token", required=True)
            env[str(var)] = token or ""
        return env

    async def _spawn(self, ctx: Context) -> asyncio.subprocess.Process:
        if not exec_enabled(origin=getattr(ctx, "origin", None)):
            if os.environ.get(ENV_ALLOW, "").strip().lower() == "file":
                raise ValueError(f"exec sources added in the web interface do not run: {ENV_ALLOW}=file allows "
                                 "only sources declared in the bootstrap file")
            raise ValueError(f"exec sources are off: the server's environment does not set {ENV_ALLOW}=1")
        argv = [str(a) for a in ctx.config["command"]]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=self._environment(ctx), start_new_session=True, limit=MAX_LINE + 1)
        except FileNotFoundError:
            raise ValueError("the command was not found (use an absolute path)") from None
        except PermissionError:
            raise ValueError("the command cannot be run (permission)") from None
        self._proc = proc
        return proc

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        # its own group: children of the command go too, also when the command itself has already exited and left
        # one behind (it would hold the pipes open; while it lives, its group id cannot be reused)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:  # pragma: no cover
            pass

    @staticmethod
    async def _drain(err: asyncio.Task) -> None:
        """Wait briefly for the stderr reader after the kill; a pipe still held open elsewhere must not hang the source."""
        try:
            await asyncio.wait_for(asyncio.shield(err), 2)
        except asyncio.TimeoutError:
            err.cancel()
            await asyncio.gather(err, return_exceptions=True)
        except Exception:  # noqa: BLE001  the reader's own failure is not the source's
            pass

    async def _stderr(self, ctx: Context, proc: asyncio.subprocess.Process) -> None:
        """Read stderr to the cap (so the command never blocks on a full pipe), keep the first bytes, log them
        reduced to printable text. Never published, never part of an error shown in the interface."""
        kept = bytearray()
        assert proc.stderr is not None
        try:
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                if len(kept) < STDERR_CAP:
                    kept += chunk[: STDERR_CAP - len(kept)]
        finally:
            if kept:
                ctx.logger.warning("command wrote to stderr: %s", clean_text(kept.decode("utf-8", "replace"), STDERR_LOG))

    @staticmethod
    def _exit_error(code: int | None) -> str:
        if code is not None and code < 0:
            return f"the command was killed by signal {-code}"
        return f"the command exited with status {code}"

    async def _lines(self, proc: asyncio.subprocess.Process, stale_after: float = 0.0):
        """Non-empty lines. With ``stale_after`` > 0 a gap longer than that (empty lines are keep-alives) raises."""
        assert proc.stdout is not None
        while True:
            try:
                if stale_after > 0:
                    try:
                        line = await asyncio.wait_for(proc.stdout.readline(), stale_after)
                    except asyncio.TimeoutError:
                        raise TimeoutError(f"the command printed nothing for {stale_after:g} s (stale_after)") from None
                else:
                    line = await proc.stdout.readline()
            except (asyncio.LimitOverrunError, ValueError):
                raise ValueError(f"a line is longer than {MAX_LINE // 1024} KiB") from None
            if not line:
                return
            if len(line) > MAX_LINE:
                raise ValueError(f"a line is longer than {MAX_LINE // 1024} KiB")
            if line.strip():
                yield line

    @staticmethod
    def _snapshot(line: bytes):
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            raise ValueError("the command printed a line that is not JSON (or nested too deeply)") from None
        return parse_snapshot(doc)

    # -- the two modes -----------------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        stream = ctx.config.get("mode", "poll") == "stream"
        self._proc = None
        try:
            if stream:
                await self._stream(ctx)
            else:
                while True:
                    await self._once(ctx)
                    await asyncio.sleep(ctx.interval)
        finally:
            await self._kill()

    async def _once(self, ctx: Context) -> None:
        timeout = float(ctx.config.get("timeout") or DEFAULT_TIMEOUT)
        proc = await self._spawn(ctx)
        err = asyncio.create_task(self._stderr(ctx, proc))
        snaps = []

        async def read() -> None:
            async for line in self._lines(proc):
                snaps.append(self._snapshot(line))
                if len(snaps) > 100:
                    raise ValueError("the command printed more than 100 snapshots")
            await proc.wait()

        try:
            await asyncio.wait_for(read(), timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"the command did not finish within {timeout:g} s") from None
        finally:
            await self._kill()
            await self._drain(err)
        if proc.returncode != 0:
            raise ConnectionError(self._exit_error(proc.returncode))
        if not snaps:
            raise ValueError("the command printed no snapshot")
        for s in snaps:  # a command may print several (partial ones): in order
            ctx.publish(s)

    async def _stream(self, ctx: Context) -> None:
        proc = await self._spawn(ctx)
        err = asyncio.create_task(self._stderr(ctx, proc))
        try:
            async for line in self._lines(proc, float(ctx.config.get("stale_after") or 0)):
                ctx.publish(self._snapshot(line))
            await proc.wait()
            raise ConnectionError(self._exit_error(proc.returncode))
        finally:
            await self._kill()
            await self._drain(err)

    async def test(self, ctx: Context) -> str:
        proc = await self._spawn(ctx)
        err = asyncio.create_task(self._stderr(ctx, proc))
        timeout = float(ctx.config.get("timeout") or DEFAULT_TIMEOUT)
        try:
            async def first():
                async for line in self._lines(proc):
                    return self._snapshot(line)
                return None

            snap = await asyncio.wait_for(first(), timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"no snapshot within {timeout:g} s") from None
        finally:
            await self._kill()
            await self._drain(err)
        if snap is None:
            raise ValueError("the command printed no snapshot")
        n = len(snap.items)
        return f"the command printed a valid snapshot with {n} item{'s' if n != 1 else ''}"


ExecPlugin.widgets = dict(WIDGETS)
