"""NOAA SWPC public products (US public domain, no key): what ``hazards`` and ``hfprop`` share to read them, and the
extra figures of the ``hfprop`` source (option ``swpc``). Read-only: ``GET`` of fixed files, nothing is sent about the
station. Each parser gives the facts of one product; an answer that is not that product is a ``ValueError``, a value
too old to be called current is left out."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Callable

from ttywall.plugin_api import Context
from ttywall.plugins._common import read_capped

BASE_URL = "https://services.swpc.noaa.gov"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MAX_BYTES = 2_000_000
DAILY_OLD = 3 * 86400.0     # the daily figures
XRAY_OLD = 1800.0           # the GOES X-ray flux, one value a minute
DRAP_OLD = 3600.0           # the D-region absorption grid, every few minutes


async def get_bytes(ctx: Context, url: str, what: str, cap: int = MAX_BYTES, accept: str = "application/json") -> bytes:
    async with ctx.http().get(url, headers={"Accept": accept, "User-Agent": USER_AGENT}) as r:
        if r.status != 200:
            raise ConnectionError(f"{what} answered HTTP {r.status}")
        return await read_capped(r, cap, what)


def load_json(raw: bytes, what: str) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError(f"unexpected answer from {what}") from None


def num(v: Any, lo: float, hi: float) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def utc(text: Any) -> float | None:
    """SWPC time stamps ('2026-12-19 09:00:00.000' or ISO, UTC) -> epoch seconds."""
    if not isinstance(text, str):
        return None
    try:
        d = datetime.fromisoformat(text.strip().replace(" ", "T").rstrip("Z"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _current(at: float | None, now: float, old: float) -> bool:
    return at is not None and -86400.0 <= now - at <= old


def _rows(raw: bytes, what: str) -> list[dict[str, Any]]:
    doc = load_json(raw, what)
    rows = [r for r in doc if isinstance(r, dict)] if isinstance(doc, list) else []
    if not rows:
        raise ValueError(f"unexpected answer from {what}")
    return rows


def f107_observed(raw: bytes, now: float) -> dict[str, Any]:
    """``f107`` (the newest noon reading, the official daily value) and ``f107_mean90``."""
    found = [(utc(r.get("time_tag")), r) for r in _rows(raw, "the SWPC 10.7 cm flux")
             if num(r.get("flux"), 1, 1000) is not None]
    found = [(t, r) for t, r in found if t is not None]
    if not found:
        raise ValueError("unexpected answer from the SWPC 10.7 cm flux")
    at, row = max(found, key=lambda x: (x[1].get("reporting_schedule") == "Noon", x[0]))
    if not _current(at, now, DAILY_OLD):
        return {}
    out: dict[str, Any] = {"f107": round(num(row["flux"], 1, 1000))}  # type: ignore[arg-type]
    mean = num(row.get("ninety_day_mean"), 1, 1000)
    if mean is not None:
        out["f107_mean90"] = round(mean)
    return out


def f107_predicted(raw: bytes, now: float) -> dict[str, Any]:
    """``f107_forecast_1`` .. ``_3``: the newest issue of the 1, 2 and 3 day forecast."""
    found = [(utc(r.get("date")), r) for r in _rows(raw, "the SWPC flux forecast")]
    found = [(t, r) for t, r in found if t is not None]
    if not found:
        raise ValueError("unexpected answer from the SWPC flux forecast")
    at, row = max(found, key=lambda x: x[0])
    if not _current(at, now, DAILY_OLD):
        return {}
    out = {}
    for day in (1, 2, 3):
        v = num(row.get(f"tencmfcst_{day}_day"), 1, 1000)
        if v is not None:
            out[f"f107_forecast_{day}"] = round(v)
    return out


def sunspot_number(raw: bytes, now: float) -> dict[str, Any]:
    """``swpc_ssn``: the SESC sunspot number of the newest day in ``daily-solar-indices.txt`` (columns year, month,
    day, 10.7 cm flux, sunspot number, ...)."""
    best: tuple[float, float] | None = None
    for line in raw.decode("ascii", "replace").splitlines():
        f = line.split()
        if len(f) < 5 or not (len(f[0]) == 4 and f[0].isdigit()):
            continue
        at, ssn = utc(f"{f[0]}-{f[1]:0>2}-{f[2]:0>2}"), num(f[4], -1000, 1000)
        if at is not None and ssn is not None and (best is None or at > best[0]):
            best = (at, ssn)
    if best is None:
        raise ValueError("unexpected answer from the SWPC daily solar indices")
    return {"swpc_ssn": round(best[1])} if _current(best[0], now, DAILY_OLD) and best[1] >= 0 else {}


def xray_class(flux: float) -> str:
    """W/m2 -> ``C1.2`` (A below 1e-7, X from 1e-4 upwards without a limit)."""
    letters = (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7), ("A", 1e-8))
    i = next((n for n, (_, base) in enumerate(letters) if flux >= base), len(letters) - 1)
    if i and round(flux / letters[i][1], 1) >= 10:  # 9.96e-7 is C1.0, not B10.0
        i -= 1
    return f"{letters[i][0]}{flux / letters[i][1]:.1f}"


def goes_xray(raw: bytes, now: float) -> dict[str, Any]:
    """``goes_xray`` / ``goes_xray_flux`` (the newest 0.1-0.8 nm value) and ``goes_xray_peak`` (highest of the file's
    six hours)."""
    found = []
    for r in _rows(raw, "the SWPC X-ray flux"):
        if r.get("energy") == "0.1-0.8nm":
            at, flux = utc(r.get("time_tag")), num(r.get("flux"), 1e-10, 1.0)
            if at is not None and flux is not None:
                found.append((at, flux))
    if not found:
        raise ValueError("unexpected answer from the SWPC X-ray flux")
    at, flux = max(found)
    if not _current(at, now, XRAY_OLD):
        return {}
    return {"goes_xray": xray_class(flux), "goes_xray_flux": flux,
            "goes_xray_peak": xray_class(max(f for _, f in found))}


def drap(raw: bytes, now: float) -> dict[str, Any]:
    """``drap_mhz``: the highest frequency anywhere on Earth that the D region now absorbs by 1 dB or more (the D-RAP
    text grid: rows ``latitude | MHz per longitude``)."""
    valid, best = None, None
    for line in raw.decode("ascii", "replace").splitlines():
        if line.startswith("#"):
            _, sep, rest = line.partition("Product Valid At :")
            if sep:
                valid = utc(rest.replace("UTC", "").strip())
        elif "|" in line:
            for cell in line.split("|", 1)[1].split():
                v = num(cell, 0, 100)
                if v is not None:
                    best = v if best is None else max(best, v)
    if valid is None or best is None:
        raise ValueError("unexpected answer from the SWPC D-RAP grid")
    return {"drap_mhz": round(best, 1)} if _current(valid, now, DRAP_OLD) else {}


# name, title, path, seconds an answer is reused, parser
PRODUCTS: tuple[tuple[str, str, str, float, Callable[[bytes, float], dict[str, Any]]], ...] = (
    ("f107", "10.7 cm flux (SWPC)", "/json/f107_cm_flux.json", 3600.0, f107_observed),
    ("forecast", "Flux forecast (SWPC)", "/json/predicted_f107cm_flux.json", 3600.0, f107_predicted),
    ("sunspots", "Sunspot number (SWPC)", "/text/daily-solar-indices.txt", 3600.0, sunspot_number),
    ("xray", "GOES X-ray flux (SWPC)", "/json/goes/primary/xrays-6-hour.json", 300.0, goes_xray),
    ("drap", "D-RAP absorption (SWPC)", "/text/drap_global_frequencies.txt", 300.0, drap),
)
