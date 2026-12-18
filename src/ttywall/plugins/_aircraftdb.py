"""Aircraft type and registration lookup for the adsb source (docs/plugins/adsb.md "Aircraft types").

A downloaded database, local lookups only: the hex address of an aircraft is never sent anywhere. The file is fetched
as a whole (default: the tar1090-db ``aircraft.csv.gz``), refreshed weekly with ETag / If-Modified-Since, kept in
``<data dir>/cache/aircraftdb`` (a cache: not in backups or exports) and read into a compact index in a background
thread, so the event loop never waits for it.

Formats (detected from the first line, plain or gzip):

* tar1090-db / readsb / Mictronics ``aircraft.csv``: no header, ``;`` separated, ``hex;registration;type;flags;...``
* OpenSky ``aircraftDatabase.csv``: comma separated with a header holding ``icao24``, ``registration``, ``typecode``

Index: the sorted hex addresses in one ``array('I')``, the registrations in fixed-width slots of one ``bytearray`` and
the type codes as 16-bit numbers into a small table: about 16 bytes per aircraft (10 MB for the 650 000 of the default
database), found by bisection.
"""

from __future__ import annotations

import asyncio
import bisect
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import re
import time
from array import array
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import aiohttp

log = logging.getLogger("ttywall.plugin.adsb.aircraftdb")

DEFAULT_URL = "https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz"
REFRESH_S = 7 * 86400.0
RETRY_MIN_S, RETRY_MAX_S = 3600.0, 86400.0
MAX_DOWNLOAD = 160 * 1024 * 1024     # bytes on the wire / on disk (OpenSky's plain CSV is about 95 MB)
MAX_ROWS = 3_000_000                 # rows read from a file; the default database has 650 000
MAX_LINE = 4096
REG_W = 10                           # registration slot width in bytes
LOAD_YIELD_EVERY = 20_000            # rows between short sleeps that hand the GIL back to the event loop
_HEX6 = re.compile(r"^[0-9a-f]{6}$")
_TYPE = re.compile(r"^[A-Z0-9]{2,4}$")
_REG = re.compile(r"^[A-Z0-9][A-Z0-9 .-]*$")

_cache_root: str | None = None


def set_cache_root(path: str | os.PathLike[str] | None) -> None:
    """``<data dir>/cache``: where downloaded databases live (None: no downloads, a local file still works)."""
    global _cache_root
    _cache_root = str(path) if path else None


def user_agent() -> str:
    try:
        from importlib.metadata import version
        v = version("ttywall")
    except Exception:  # noqa: BLE001
        v = "0"
    return f"ttywall/{v} (+https://github.com/mzac/ttywall)"


# ---- the index ------------------------------------------------------------------------------------------------

class AircraftIndex:
    """hex -> (type code, registration); built once, read-only afterwards, safe to read from any thread."""

    def __init__(self, hexes: array, regs: bytearray, types: array, type_names: list[str]) -> None:
        self._hex, self._regs, self._types, self._names = hexes, regs, types, type_names

    def __len__(self) -> int:
        return len(self._hex)

    def lookup(self, hex_: str) -> tuple[str, str] | None:
        try:
            n = int(hex_, 16)
        except (TypeError, ValueError):
            return None
        i = bisect.bisect_left(self._hex, n)
        if i >= len(self._hex) or self._hex[i] != n:
            return None
        reg = bytes(self._regs[i * REG_W:(i + 1) * REG_W]).rstrip(b"\0").decode("ascii", "replace")
        return self._names[self._types[i]], reg

    @classmethod
    def build(cls, rows: Iterable[tuple[int, str, str]], *, tick: Callable[[], None] | None = None) -> "AircraftIndex":
        hexes: array = array("I")
        regs = bytearray()
        types: array = array("H")
        names: list[str] = [""]
        ids: dict[str, int] = {"": 0}
        ordered = True
        for n, reg, typ in rows:
            if hexes and n <= hexes[-1]:
                ordered = False
            tid = ids.get(typ)
            if tid is None:
                tid = len(names) if len(names) < 65535 else 0
                if tid:
                    ids[typ] = tid
                    names.append(typ)
            hexes.append(n)
            types.append(tid)
            regs += reg.encode("ascii", "replace")[:REG_W].ljust(REG_W, b"\0")
            if tick is not None and len(hexes) % LOAD_YIELD_EVERY == 0:
                tick()
        if not ordered:  # a file that is not sorted (OpenSky's is): sort by address, the later row of a duplicate wins
            perm = sorted(range(len(hexes)), key=hexes.__getitem__)
            h2: array = array("I")
            t2: array = array("H")
            r2 = bytearray()
            for i in perm:
                if h2 and h2[-1] == hexes[i]:
                    h2.pop(), t2.pop()
                    del r2[-REG_W:]
                h2.append(hexes[i])
                t2.append(types[i])
                r2 += regs[i * REG_W:(i + 1) * REG_W]
            hexes, types, regs = h2, t2, r2
        return cls(hexes, regs, types, names)


# ---- parsing --------------------------------------------------------------------------------------------------

def _open_text(path: str) -> io.TextIOBase:
    f = open(path, "rb")
    magic = f.read(2)
    f.seek(0)
    raw: Any = gzip.GzipFile(fileobj=f) if magic == b"\x1f\x8b" else f
    return io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")


def _row(hex_: str, reg: str, typ: str) -> tuple[int, str, str] | None:
    hex_ = hex_.strip().lower()
    if not _HEX6.match(hex_):
        return None
    reg = reg.strip().upper()
    typ = typ.strip().upper()
    reg, typ = reg if _REG.match(reg) else "", typ if _TYPE.match(typ) else ""
    if not reg and not typ:  # nothing to show (tar1090-db's "Miscode" rows): no slot in the index
        return None
    return int(hex_, 16), reg, typ


def parse_rows(lines: Iterator[str]) -> Iterator[tuple[int, str, str]]:
    """The (hex, registration, type) rows of a database file in either supported format."""
    first = next(lines, None)
    if first is None:
        return
    first = first.lstrip("\ufeff")
    if "icao24" in first.lower():  # OpenSky
        head = next(csv.reader([first]))
        col = {h.strip().strip('"').lower(): i for i, h in enumerate(head)}
        try:
            ih, ir, it = col["icao24"], col["registration"], col["typecode"]
        except KeyError:
            raise ValueError("a CSV with an icao24 column but no registration or typecode column") from None
        need = max(ih, ir, it)
        for rec in csv.reader(lines):
            if len(rec) > need:
                r = _row(rec[ih], rec[ir], rec[it])
                if r is not None:
                    yield r
        return
    if ";" not in first:
        raise ValueError("not a known aircraft database format (expected tar1090-db or OpenSky CSV)")
    for line in _chain(first, lines):
        if len(line) > MAX_LINE:
            continue
        f = line.rstrip("\r\n").split(";", 4)
        if len(f) >= 3:
            r = _row(f[0], f[1], f[2])
            if r is not None:
                yield r


def _chain(first: str, rest: Iterator[str]) -> Iterator[str]:
    yield first
    yield from rest


def load_index(path: str, *, tick: Callable[[], None] | None = None) -> AircraftIndex:
    """Read a database file (plain or gzip) into an index. Raises ``ValueError`` for a file with no usable rows."""
    with _open_text(path) as fp:
        def limited() -> Iterator[str]:
            for i, line in enumerate(fp):
                if i >= MAX_ROWS:
                    return
                yield line
        idx = AircraftIndex.build(parse_rows(limited()), tick=tick)
    if not len(idx):
        raise ValueError("the aircraft database has no usable rows")
    return idx


# ---- the database object --------------------------------------------------------------------------------------

def is_local(url: str) -> str | None:
    """The file path when ``url`` names a local file (``/path``, ``file:///path``), else None."""
    if url.startswith("file://"):
        return url[7:]
    return url if url.startswith("/") else None


class AircraftDb:
    """One database (per URL, shared by every adsb source using it): cached file, background load, weekly refresh."""

    def __init__(self, url: str, cache_root: str | None, *, now: Callable[[], float] = time.time,
                 refresh_s: float = REFRESH_S) -> None:
        self.url, self.now, self.refresh_s = url, now, refresh_s
        self.local = is_local(url)
        key = hashlib.sha256(url.encode()).hexdigest()[:12]
        d = Path(cache_root) / "aircraftdb" if cache_root else None
        self.dir = d
        self.file = (d / f"{key}.db") if d else None
        self.meta_file = (d / f"{key}.json") if d else None
        self.index: AircraftIndex | None = None
        self.state = "idle"       # idle | loading | ready | missing | failed (for status text and tests)
        self.error = ""
        self.fetched_at = 0.0
        self._loaded_sig: tuple[float, int] | None = None
        self._loading = False
        self._warned = False
        self._fails = 0
        self._next_check = 0.0
        self._task: asyncio.Task | None = None
        self._users = 0

    # -- lookups (any thread)
    def lookup(self, hex_: str) -> tuple[str, str] | None:
        idx = self.index
        return idx.lookup(hex_) if idx is not None else None

    # -- lifecycle
    def acquire(self) -> None:
        """Called by each source using the database: the first starts the refresh task (needs a running loop)."""
        self._users += 1
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())

    def release(self) -> None:
        self._users -= 1
        if self._users <= 0 and self._task is not None:
            self._task.cancel()
            self._task = None
            self._users = 0

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    await self.step(loop)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 never end the task
                    self._failed(f"{type(e).__name__}: {e}")
                await asyncio.sleep(max(5.0, min(3600.0, self._next_check - self.now())))
        except asyncio.CancelledError:
            pass

    async def step(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Load what is on disk (once, in a thread), then refresh when due. One call = one round."""
        loop = loop or asyncio.get_running_loop()
        if self.local:
            await self._load_local(loop)
            self._next_check = self.now() + 3600.0
            return
        if self.file is None or self.meta_file is None:
            if not self._warned:
                self._warned = True
                log.warning("aircraft database: no data directory, nothing to cache a download in (set "
                            "aircraft_db_url to a local file, or aircraft_db: off)")
            self.state = "missing"
            self._next_check = self.now() + 86400.0
            return
        meta = self._meta()
        if self.index is None and self.file.exists():
            if await self._load(loop, str(self.file)):
                self.fetched_at = float(meta.get("fetched_at") or 0.0)
            else:  # a damaged cached copy: drop it and download a fresh one now (no 304 against a bad file)
                self.file.unlink(missing_ok=True)
                meta = {}
                self._fails = 0
        now = self.now()
        due = float(meta.get("checked_at") or 0.0) + self.refresh_s
        if self.index is None or now >= due:
            if self.index is not None or not self._fails or now >= self._next_check:
                await self._refresh(loop, meta)
        if self._fails == 0:
            self._next_check = float(self._meta().get("checked_at") or now) + self.refresh_s

    def _meta(self) -> dict[str, Any]:
        try:
            return json.loads(self.meta_file.read_text()) if self.meta_file else {}
        except (OSError, ValueError):
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        assert self.meta_file is not None
        tmp = self.meta_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta))
        os.replace(tmp, self.meta_file)

    def _failed(self, why: str) -> None:
        self._fails += 1
        self.error = why
        if self.index is None:
            self.state = "failed"
        self._next_check = self.now() + min(RETRY_MAX_S, RETRY_MIN_S * 2 ** (self._fails - 1))
        if self._fails == 1:  # once per streak: the next tries are quiet
            log.warning("aircraft database: %s (types stay empty or come from the cached copy; retrying later)", why)

    async def _load_local(self, loop: asyncio.AbstractEventLoop) -> None:
        assert self.local
        try:
            st = os.stat(self.local)
        except OSError as e:
            self._failed(f"cannot read {self.local}: {e.strerror}")
            return
        sig = (st.st_mtime, st.st_size)
        if sig != self._loaded_sig:
            await self._load(loop, self.local, sig)

    async def _load(self, loop: asyncio.AbstractEventLoop, path: str, sig: tuple[float, int] | None = None) -> bool:
        """Parse ``path`` in a worker thread and swap the index in. False (and the old index kept) on a bad file."""
        self.state = "loading" if self.index is None else self.state
        self._loading = True
        try:
            idx = await loop.run_in_executor(None, lambda: load_index(path, tick=lambda: time.sleep(0.002)))
        except (OSError, ValueError, EOFError, gzip.BadGzipFile) as e:
            self._failed(f"cannot read the database: {e}")
            return False
        finally:
            self._loading = False
        self.index, self.state, self.error, self._fails = idx, "ready", "", 0
        self._loaded_sig = sig
        log.info("aircraft database: %d aircraft loaded", len(idx))
        return True

    async def _refresh(self, loop: asyncio.AbstractEventLoop, meta: dict[str, Any]) -> None:
        assert self.file is not None and self.dir is not None
        self.dir.mkdir(parents=True, exist_ok=True)
        headers = {"User-Agent": user_agent(), "Accept": "*/*"}
        if self.file.exists() and meta.get("url") == self.url:
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]
        tmp = self.file.with_suffix(".db.part")
        timeout = aiohttp.ClientTimeout(total=600, connect=20, sock_read=60)
        try:
            # own session: the source's shared one carries the receiver's TLS pin / CA / verify setting
            async with aiohttp.ClientSession(timeout=timeout, raise_for_status=False) as s:
                async with s.get(self.url, headers=headers, allow_redirects=True) as r:
                    if r.status == 304:
                        meta.update(checked_at=self.now())
                        self._write_meta(meta)
                        self._fails = 0
                        return
                    if r.status != 200:
                        raise ConnectionError(f"the download answered HTTP {r.status}")
                    got = 0
                    with open(tmp, "wb") as fp:
                        async for chunk in r.content.iter_chunked(64 * 1024):
                            got += len(chunk)
                            if got > MAX_DOWNLOAD:
                                raise ValueError(f"the download is larger than {MAX_DOWNLOAD // (1024 * 1024)} MiB")
                            fp.write(chunk)
                    new = {"url": self.url, "etag": r.headers.get("ETag", ""),
                           "last_modified": r.headers.get("Last-Modified", ""), "fetched_at": self.now(),
                           "checked_at": self.now(), "size": got}
            try:
                idx = await loop.run_in_executor(None, lambda: load_index(str(tmp), tick=lambda: time.sleep(0.002)))
            except (OSError, ValueError, EOFError, gzip.BadGzipFile) as e:
                raise ValueError(f"the download is not a usable database ({e})") from None
            os.replace(tmp, self.file)  # atomic: a half-written or bad download never replaces the good copy
            self._write_meta(new)
            self.index, self.state, self.error, self._fails, self.fetched_at = idx, "ready", "", 0, new["fetched_at"]
            log.info("aircraft database: %d aircraft downloaded", len(idx))
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
            self._failed(f"download failed: {type(e).__name__}: {e}".replace(self.url, "<url>"))
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass


_dbs: dict[tuple[str, str | None], AircraftDb] = {}


def get_db(url: str) -> AircraftDb:
    """The shared database object for ``url`` (one per URL and cache directory, so two sources do not load it twice)."""
    key = (url, _cache_root)
    db = _dbs.get(key)
    if db is None:
        db = _dbs[key] = AircraftDb(url, _cache_root)
    return db
