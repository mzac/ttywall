"""hfprop plugin: HF propagation and solar conditions for a shack wall (docs/plugins/hfprop.md).

Read-only, receive-only: one ``GET`` of the public HAMQSL solar XML (``<url>/solarxml.php``, N0NBH, no key, no
account). It carries the solar flux, sunspots, A and K index, X-ray class, solar wind, Bz, MUF and the calculated
day/night band conditions per band group. With ``swpc: true`` also NOAA SWPC's
observed and predicted 10.7 cm flux, sunspot number, GOES X-ray flux and D-RAP absorption (``plugins/_swpc.py``),
as facts. Nothing is a problem unless a threshold is set (``warn_kp``, ``warn_xray``,
...). No callsign or locator is needed or read. Please credit HAMQSL.com (https://www.hamqsl.com/solar.html); the
data changes about every three hours, so the default interval is one hour.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from typing import Any, Callable, Mapping
from xml.parsers import expat

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, Cell, ProblemsWidget,
                                     draw_table, meter_row, notice, read_capped)
from ttywall.plugins._hfprop_box import PixelBands
from ttywall.plugins._swpc import BASE_URL as SWPC_URL
from ttywall.plugins._swpc import PRODUCTS, get_bytes

MAX_BYTES = 200_000
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
QUALITY = {"poor": 0, "fair": 1, "good": 2}
QUALITY_FG = {0: C_RED, 1: C_YELLOW, 2: C_GREEN}
BAND_RE = re.compile(r"^[0-9]{1,3}m(-[0-9]{1,3}m)?$")
XRAY_RE = re.compile(r"^([ABCMX])([0-9]{1,2}(?:\.[0-9])?)$")
XRAY_BASE = {"A": 1e-8, "B": 1e-7, "C": 1e-6, "M": 1e-5, "X": 1e-4}
XRAY_CHOICES = ["M1", "M5", "X1", "X10"]
GEOMAG_WORDS = 40
MAX_ROWS = 16  # band groups and VHF phenomena kept from one answer (the feed has 4 and about 6)
MIN_FETCH = 3600.0  # seconds: HAMQSL asks for no more than hourly polling; a shorter interval reuses the last answer


def clean(v: Any, n: int) -> str:
    """Untrusted text from the feed: printable ASCII, single spaces, at most ``n`` characters."""
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c if " " <= c <= "~" else " " for c in v).split())[:n]


class _Refused(ValueError):
    pass


def parse_xml(raw: bytes) -> dict[str, Any]:
    """The ``solardata`` element as ``{tag: text}`` plus ``bands`` [(name, time, text)] and ``vhf`` [(name, location,
    text)]. Any DOCTYPE or entity declaration is refused; a document that is not solar data is a ValueError."""
    def refuse(*_a: Any) -> None:
        raise _Refused("the answer carries a DOCTYPE or entity declaration; refused")

    out: dict[str, Any] = {"bands": [], "vhf": []}
    stack: list[tuple[str, dict[str, str]]] = []
    buf: list[str] = []

    def start(tag: str, attrs: dict[str, str]) -> None:
        stack.append((tag, attrs))
        buf.clear()

    def end(tag: str) -> None:
        name, attrs = stack.pop()
        text = "".join(buf).strip()
        buf.clear()
        if len(stack) == 2 and stack[-1][0] == "solardata":
            out.setdefault(name, text)
        elif len(stack) == 3 and stack[-1][0] == "calculatedconditions" and name == "band":
            out["bands"].append((attrs.get("name", ""), attrs.get("time", ""), text))
        elif len(stack) == 3 and stack[-1][0] == "calculatedvhfconditions" and name == "phenomenon":
            out["vhf"].append((attrs.get("name", ""), attrs.get("location", ""), text))

    p = expat.ParserCreate()
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.UnparsedEntityDeclHandler = refuse
    p.NotationDeclHandler = refuse
    p.ExternalEntityRefHandler = refuse
    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = buf.append
    try:
        p.Parse(raw, True)
    except expat.ExpatError:
        raise ValueError("unexpected answer from the solar feed") from None
    except _Refused:
        raise
    if "solarflux" not in out and "kindex" not in out and not out["bands"]:
        raise ValueError("unexpected answer from the solar feed")
    return out


def _num(v: Any, lo: float, hi: float) -> float | None:
    if not isinstance(v, str):
        return None
    try:
        f = float(v.strip())
    except ValueError:
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def xray_flux(text: str) -> tuple[str, float] | None:
    """``"M1.2"`` -> ("M1.2", 1.2e-5)."""
    m = XRAY_RE.match(text.strip().upper())
    if not m:
        return None
    return m.group(0), float(m.group(2)) * XRAY_BASE[m.group(1)]


def _fact_key(band: str, when: str) -> str:
    return f"band_{band.replace('-', '_')}_{when}"


class HfPropPlugin(Plugin):
    api = 1
    name = "hfprop"
    title = "HF propagation (HAMQSL)"
    category = "space"
    page_scenes = ("hfprop",)
    summary = "Solar flux, K index, X-ray and calculated day/night HF band conditions (HAMQSL.com)."
    keywords = ("ham", "amateur radio", "hf", "propagation", "solar flux", "sfi", "k index", "muf", "bands", "hamqsl", "n0nbh",
                "shortwave", "space weather")
    default_interval = 3600.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "warn_kp": {"type": "number", "minimum": 0, "maximum": 9, "title": "Warn from K index",
                        "description": "Unset: the K index is never a problem (K 5 is a G1 storm)",
                        "x-ttywall": {"order": 1}},
            "crit_kp": {"type": "number", "minimum": 0, "maximum": 9, "title": "Critical from K index",
                        "x-ttywall": {"order": 2}},
            "warn_xray": {"enum": XRAY_CHOICES, "title": "Warn from X-ray class",
                          "description": "Unset: the X-ray class is never a problem (M5 is an R2, X1 an R3 radio blackout)",
                          "x-ttywall": {"order": 3}},
            "crit_xray": {"enum": XRAY_CHOICES, "title": "Critical from X-ray class", "x-ttywall": {"order": 4}},
            "url": {"type": "string", "format": "uri", "default": "https://www.hamqsl.com", "title": "HAMQSL URL",
                    "description": "Change only for a mirror or a test server",
                    "x-ttywall": {"order": 5, "advanced": True}},
            "swpc": {"type": "boolean", "default": False, "title": "NOAA SWPC extras",
                     "description": "Also read the observed and predicted 10.7 cm flux, sunspot number, GOES X-ray flux "
                                    "and D-RAP absorption from NOAA SWPC", "x-ttywall": {"order": 6}},
            "swpc_url": {"type": "string", "format": "uri", "default": SWPC_URL, "title": "SWPC URL",
                         "description": "Change only for a mirror or a test server",
                         "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._last: tuple[float, str, dict[str, Any]] | None = None  # (fetched at, url, parsed document)
        self._swpc: dict[str, tuple[float, str, bytes]] = {}          # per product: (fetched at, url, answer)

    async def _fetch(self, ctx: Context) -> dict[str, Any]:
        """The parsed feed; within ``MIN_FETCH`` seconds of the last good answer that answer is reused (polite)."""
        url = str(ctx.config.get("url") or "https://www.hamqsl.com").rstrip("/") + "/solarxml.php"
        now = self._now()
        if self._last is not None and self._last[1] == url and 0 <= now - self._last[0] < MIN_FETCH:
            return self._last[2]
        async with ctx.http().get(url, headers={"Accept": "application/xml", "User-Agent": USER_AGENT}) as r:
            if r.status != 200:
                raise ConnectionError(f"the solar feed answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BYTES, "the solar feed")
        doc = parse_xml(raw)
        self._last = (now, url, doc)
        return doc

    async def _extras(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        """The SWPC figures into ``facts``. A product that cannot be read is an ``unknown`` row; the others and the
        HAMQSL data stay."""
        base = str(ctx.config.get("swpc_url") or SWPC_URL).rstrip("/")
        items: list[Item] = []
        now = self._now()

        async def answer(name: str, title: str, path: str, keep: float) -> tuple[float, str, bytes]:
            url, got = base + path, self._swpc.get(name)
            if got is not None and got[1] == url and 0 <= now - got[0] < keep:
                return got
            return now, url, await get_bytes(ctx, url, title, accept="*/*")

        # together: a host that does not answer costs one timeout, not five
        answers = await asyncio.gather(*(answer(*p[:4]) for p in PRODUCTS), return_exceptions=True)
        for (name, title, _, _, parse), got in zip(PRODUCTS, answers):
            try:
                if isinstance(got, BaseException):
                    raise got
                facts.update(parse(got[2], now))
                self._swpc[name] = got  # only an answer that could be read is reused
            except Exception as e:
                ctx.logger.debug("%s: %s", title, type(e).__name__)
                items.append(Item(f"swpc/{name}", title, Severity.UNKNOWN, "could not be read",
                                  labels={"kind": "error"}))
        return items

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        doc = await self._fetch(ctx)
        facts: dict[str, Any] = {"credit": "HAMQSL.com", "credit_required": True}     # #805: they ask to be named
        items: list[Item] = []
        for key, tag, lo, hi in (("sfi", "solarflux", 0, 1000), ("ssn", "sunspots", 0, 1000), ("a", "aindex", 0, 400),
                                 ("k", "kindex", 0, 9), ("k_night", "kindexnt", 0, 9), ("solarwind", "solarwind", 0, 3000),
                                 ("bz", "magneticfield", -200, 200), ("muf", "muf", 0, 100), ("fof2", "fof2", 0, 100),
                                 ("protons", "protonflux", 0, 1e12), ("electrons", "electonflux", 0, 1e12)):
            v = _num(doc.get(tag), lo, hi)
            if v is not None:
                facts[key] = int(v) if v == int(v) and key in ("sfi", "ssn", "a", "solarwind") else round(v, 2)
        xr = xray_flux(doc.get("xray", ""))
        if xr:
            facts["xray"], facts["xray_flux"] = xr[0], xr[1]
        geo = clean(doc.get("geomagfield"), GEOMAG_WORDS)
        if geo:
            facts["geomag"] = geo
        noise = clean(doc.get("signalnoise"), 12)
        if noise:
            facts["noise"] = noise
        updated = clean(doc.get("updated"), 24)
        if updated:
            facts["updated"] = updated
        for key in ("warn_kp", "crit_kp"):          # the limits, for the marks on the pictures' scales
            if (limit := _thr(cfg, key)) is not None:
                facts[key] = limit
        for key in ("warn_xray", "crit_xray"):
            if isinstance(cfg.get(key), str):
                facts[key] = cfg[key]
        # solar items
        warn_k, crit_k = _thr(cfg, "warn_kp"), _thr(cfg, "crit_kp")
        if "k" in facts:
            sev = Severity.CRIT if crit_k is not None and facts["k"] >= crit_k else (
                Severity.WARN if warn_k is not None and facts["k"] >= warn_k else Severity.OK)
            items.append(Item("solar/k", "K index", sev, f"K {facts['k']:g}" + (f", {geo}" if geo else ""),
                              labels={"kind": "k", "k": f"{facts['k']:g}", "geomag": geo}))
        if xr:
            sev = Severity.OK
            if _xray_ge(xr[1], cfg.get("crit_xray")):
                sev = Severity.CRIT
            elif _xray_ge(xr[1], cfg.get("warn_xray")):
                sev = Severity.WARN
            items.append(Item("solar/xray", "X-ray flux", sev, f"X-ray {xr[0]}", labels={"kind": "xray", "xray": xr[0]}))
        if "sfi" in facts:
            items.append(Item("solar/sfi", "Solar flux", Severity.OK, f"SFI {facts['sfi']}",
                              labels={"kind": "sfi", "sfi": str(facts["sfi"]), "ssn": str(facts.get("ssn", "")),
                                      "a": str(facts.get("a", ""))}))
        # band groups: one item per group with the day and night condition
        groups: dict[str, dict[str, str]] = {}
        for name, when, text in doc["bands"]:
            q = QUALITY.get(text.strip().lower())
            if not BAND_RE.match(name) or when not in ("day", "night") or q is None:
                continue
            if name not in groups and len(groups) >= MAX_ROWS:
                continue
            groups.setdefault(name, {})[when] = text.strip().lower()
            facts[_fact_key(name, when)] = q
        for name, d in groups.items():
            items.append(Item(f"band/{name}", name, Severity.OK,
                              f"day {d.get('day', '?')}, night {d.get('night', '?')}",
                              labels={"kind": "band", "day": d.get("day", ""), "night": d.get("night", "")}))
        vhf: set[str] = set()
        for name, loc, text in doc["vhf"]:
            n, l, t = clean(name, 24).replace("/", "-"), clean(loc, 24).replace("/", "-"), clean(text, 24)
            if n and t and len(vhf) < MAX_ROWS and f"{n}/{l}" not in vhf:
                vhf.add(f"{n}/{l}")
                items.append(Item(f"vhf/{n}/{l}", f"{n} {l}".strip(), Severity.OK, t,
                                  labels={"kind": "vhf", "name": n, "location": l, "state": t}))
        if not items:
            raise ValueError("unexpected answer from the solar feed")
        if cfg.get("swpc"):
            items += await self._extras(ctx, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        self._last = None  # Test always asks the feed
        self._swpc.clear()
        snap = await self.poll(ctx)
        bands = sum(1 for i in snap.items if i.labels.get("kind") == "band")
        sfi = snap.facts.get("sfi")
        return f"connected; {bands} band groups" + (f", SFI {sfi}" if sfi is not None else "")


def _thr(config: Mapping[str, Any], key: str) -> float | None:
    v = config.get(key)
    return None if v is None or isinstance(v, bool) else float(v)


def _xray_ge(flux: float, limit: Any) -> bool:
    if not isinstance(limit, str):
        return False
    x = xray_flux(limit)
    return x is not None and flux >= x[1]


# ---- widgets ---------------------------------------------------------------------------------------------------

BAND_COLUMNS = (Column("BAND", 7, 9), Column("DAY", 4, 5), Column("NIGHT", 5, 5))


class BandsWidget(PixelBands):
    """Calculated conditions per band group, day and night (Poor red, Fair yellow, Good green). Footer: HAMQSL.com.
    On a graphics display whose client shows pixel boxes it is a picture with the K index and X-ray class beside the
    table (``plugins/_hfprop_box.py``). Options: ``pixels``."""

    size_hints = SizeHints((32, 6), (60, 12), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        bands = [i for i in view.items if i.labels.get("kind") == "band"]
        if not bands:
            notice(canvas, view, "no data")
            return
        rows = []
        for it in bands:
            cells: list[Cell] = [Cell(it.title, C_WHITE)]
            for when in ("day", "night"):
                t = it.labels.get(when, "")
                cells.append(Cell(t.capitalize() if t else "-", QUALITY_FG.get(QUALITY.get(t, -1), C_GREY), t == "good"))
            rows.append(tuple(cells))
        draw_table(canvas, BAND_COLUMNS, rows)
        if canvas.h >= len(rows) + 3:
            canvas.text_ellipsis(0, canvas.h - 1, "HAMQSL.com", canvas.w, C_DIM)


class SolarWidget:
    """Solar flux, sunspots, A, K (bar 0-9), X-ray class, solar wind and Bz, MUF. Footer: HAMQSL.com."""

    size_hints = SizeHints((32, 5), (60, 12), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not any(k in f for k in ("sfi", "k", "xray")):
            notice(canvas, view, "no data")
            return
        by = {i.key: i for i in view.items}
        y = 0
        k = by.get("solar/k")
        if "k" in f and canvas.h > 0:
            meter_row(canvas, y, "K", float(f["k"]) / 9.0, f"{float(f['k']):g}",
                      SEV_FG.get(k.severity, C_GREY) if k else C_GREY, 3, 3)
            y += 1
        parts = [("SFI", f.get("sfi")), ("SSN", f.get("ssn")), ("A", f.get("a")), ("X-ray", f.get("xray")),
                 ("Wind", None if f.get("solarwind") is None else f"{f['solarwind']} km/s"),
                 ("Bz", f.get("bz")), ("MUF", None if f.get("muf") is None else f"{f['muf']} MHz")]
        forecast = " ".join(f"{f[k]}" for k in ("f107_forecast_1", "f107_forecast_2", "f107_forecast_3") if k in f)
        swpc = [("10.7", f.get("f107")), ("Fcst", forecast or None), ("GOES", f.get("goes_xray")),
                ("D-RAP", None if f.get("drap_mhz") is None else f"{f['drap_mhz']:g} MHz")]
        parts = [(n, v) for n, v in parts + swpc if v is not None]
        # two columns when wide, one otherwise
        cols = 2 if canvas.w >= 36 else 1
        for i, (n, v) in enumerate(parts):
            row, col = y + i // cols, i % cols
            if row >= canvas.h:
                break
            x = col * (canvas.w // cols)
            fg = C_WHITE
            if n == "X-ray" and (xr := by.get("solar/xray")) is not None:
                fg = SEV_FG.get(xr.severity, C_WHITE)
            canvas.text_ellipsis(x, row, f"{n:<5} {v}", max(0, canvas.w // cols - 1), fg)
        end = y + (len(parts) + cols - 1) // cols
        extras = any(v is not None for _, v in swpc)
        if end < canvas.h and (extras or canvas.h >= end + 2):  # the longer list still names its sources at 40x8
            credit = "HAMQSL.com, NOAA SWPC" if extras else "HAMQSL.com"
            canvas.text_ellipsis(0, canvas.h - 1, credit, canvas.w, C_DIM)


HfPropPlugin.widgets = {"bands": BandsWidget, "solar": SolarWidget, "problems": ProblemsWidget}
