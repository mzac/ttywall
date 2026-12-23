"""RTSP pictures through ``ffmpeg`` (docs/design/cameras.md 3.2). Read-only: ffmpeg only reads the stream, and is
killed when the generator is closed. Built-in plugins only.

* ``stream``: one ffmpeg kept running, ``fps=1/interval``, PPM pictures on a pipe.
* ``grab``: one ffmpeg per picture (``-frames:v 1``), for slow intervals.

The URL (with credentials, built in memory by the caller) is in ffmpeg's argv while it runs: processes of the same
user can read it in ``/proc/<pid>/cmdline``. It is never logged and stderr is redacted before it becomes an error."""
from __future__ import annotations

import asyncio
import os
from contextlib import aclosing
import re
import shutil
from typing import Any, AsyncIterator, Callable

from ttywall.plugins._camera import MAX_PICTURE

NOT_INSTALLED = "ffmpeg is not installed (RTSP needs it; snapshot cameras work without)"
MAX_SIDE_W = 1920
MIN_WATCHDOG = 15.0   # seconds without a picture before a running stream is killed
_URL = re.compile(r"(?i)\b(?:rtsps?|https?)://\S+")


def find_ffmpeg() -> str | None:
    p = os.environ.get("TTYWALL_FFMPEG")
    if p:
        return p if os.access(p, os.X_OK) else None
    return shutil.which("ffmpeg")


def argv(binary: str, url: str, *, interval: float, transport: str = "tcp", grab: bool = False) -> list[str]:
    a = [binary, "-nostdin", "-hide_banner", "-loglevel", "error"]
    if url.lower().startswith(("rtsp://", "rtsps://")):
        a += ["-rtsp_transport", transport if transport in ("tcp", "udp") else "tcp"]
    a += ["-i", url, "-an"]
    scale = f"scale='min({MAX_SIDE_W},iw)':-2"
    if grab:
        a += ["-vf", scale, "-frames:v", "1"]
    else:
        a += ["-vf", f"fps={1.0 / max(0.1, interval):.6g},{scale}"]
    return a + ["-f", "image2pipe", "-c:v", "ppm", "pipe:1"]


async def read_ppm(reader: asyncio.StreamReader, limit: int = MAX_PICTURE) -> AsyncIterator[bytes]:
    """Whole PPM pictures from ``reader`` (ffmpeg writes exactly ``P6\\nW H\\n255\\n`` and the pixels) until EOF;
    anything else ends the stream with ``ValueError``."""
    while True:
        try:
            l1 = await reader.readuntil(b"\n")
        except asyncio.IncompleteReadError as e:
            if not e.partial:
                return
            raise ValueError("ffmpeg output is cut off" if e.partial.startswith(b"P6") else
                             "ffmpeg output is not a PPM picture") from None
        except asyncio.LimitOverrunError:
            raise ValueError("ffmpeg output is not a PPM picture") from None
        try:
            l2 = await reader.readuntil(b"\n")
            l3 = await reader.readuntil(b"\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            raise ValueError("ffmpeg output is not a PPM picture") from None
        m = re.fullmatch(rb"(\d{1,5}) (\d{1,5})\n", l2)
        if l1 != b"P6\n" or not m or l3 != b"255\n":
            raise ValueError("ffmpeg output is not a PPM picture")
        n = int(m.group(1)) * int(m.group(2)) * 3
        if not n or n > limit:
            raise ValueError("picture too large")
        try:
            body = await reader.readexactly(n)
        except asyncio.IncompleteReadError:
            raise ValueError("ffmpeg output is cut off") from None
        yield l1 + l2 + l3 + body


def _clean(text: str, secrets: list[str]) -> str:
    from ttywall.core.scheduler import redact

    text = _URL.sub("<url>", text)
    return redact(text, secrets).strip()


async def _drain(stream: asyncio.StreamReader) -> None:
    try:
        while await stream.read(1 << 20):
            pass
    except (RuntimeError, ConnectionError):   # another reader is still on the stream
        pass


async def _stop(proc: asyncio.subprocess.Process, errtask: asyncio.Task | None = None) -> None:
    """Terminate, then kill, and reap. The pipes are read to their end meanwhile: ``wait()`` returns only once they
    are closed, and a pipe that stopped being read because its buffer is full (pictures nobody takes) never is."""
    if errtask is not None:
        await asyncio.gather(errtask, return_exceptions=True)      # one reader per stream
    drains = [asyncio.ensure_future(_drain(s)) for s in (proc.stdout, proc.stderr) if s is not None]
    try:
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 2.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
    finally:
        await asyncio.gather(*drains, return_exceptions=True)


async def _spawn(a: list[str]) -> asyncio.subprocess.Process:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "LANG": "C"}
    return await asyncio.create_subprocess_exec(*a, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env, start_new_session=True)


async def _tail(stream: asyncio.StreamReader, keep: list[bytes]) -> None:
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            return
        keep.append(chunk)
        while sum(map(len, keep)) > 2048:
            keep.pop(0)


async def pictures(url: str, *, interval: float, transport: str = "tcp", mode: str = "stream",
                   secrets: Callable[[], list[str]] = lambda: [], grab_timeout: float = 25.0) -> AsyncIterator[bytes]:
    """PPM pictures of an RTSP(S) stream. Raises ``ConnectionError`` with a redacted reason (ffmpeg missing, exited,
    no picture for too long)."""
    binary = find_ffmpeg()
    if binary is None:
        raise ConnectionError(NOT_INSTALLED)
    if mode == "grab":
        while True:
            t0 = asyncio.get_running_loop().time()
            async with aclosing(_run(binary, url, interval, transport, True, secrets, grab_timeout)) as it:
                async for pic in it:
                    yield pic
            await asyncio.sleep(max(0.0, interval - (asyncio.get_running_loop().time() - t0)))
    else:
        async with aclosing(_run(binary, url, interval, transport, False, secrets,
                                 max(MIN_WATCHDOG, 3 * interval))) as it:
            async for pic in it:
                yield pic


async def _run(binary: str, url: str, interval: float, transport: str, grab: bool,
               secrets: Callable[[], list[str]], watchdog: float) -> AsyncIterator[bytes]:
    proc = await _spawn(argv(binary, url, interval=interval, transport=transport, grab=grab))
    err: list[bytes] = []
    errtask = asyncio.ensure_future(_tail(proc.stderr, err))   # type: ignore[arg-type]
    got = 0
    it = read_ppm(proc.stdout)   # type: ignore[arg-type]
    try:
        while True:
            try:
                pic = await asyncio.wait_for(it.__anext__(), watchdog)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                raise ConnectionError("no picture from ffmpeg for too long") from None
            except ValueError as e:
                raise ConnectionError(str(e)) from None
            got += 1
            yield pic
            if grab:
                break
        if grab and got:
            return
        try:
            await asyncio.wait_for(proc.wait(), 2.0)
        except asyncio.TimeoutError:
            pass
        await asyncio.gather(errtask, return_exceptions=True)
        why = _clean(b"".join(err).decode("utf-8", "replace"), secrets())
        last = why.splitlines()[-1] if why else ""
        raise ConnectionError(f"ffmpeg ended: {last[:100]}" if last else "ffmpeg ended")
    finally:
        # ffmpeg is ALWAYS stopped and reaped, even when a second cancellation lands during this cleanup: the stop
        # runs shielded (terminate, 2 s, kill, wait) and finishes on its own if this task is cancelled meanwhile
        errtask.cancel()
        stop = asyncio.ensure_future(_stop(proc, errtask))
        try:
            await it.aclose()
        finally:
            await asyncio.shield(stop)
            await asyncio.gather(errtask, return_exceptions=True)


async def probe_one(url: str, *, transport: str, secrets: Callable[[], list[str]]) -> bytes:
    async for pic in pictures(url, interval=1.0, transport=transport, mode="grab", secrets=secrets):
        return pic
    raise ConnectionError("ffmpeg gave no picture")
