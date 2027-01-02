"""What the HF propagation pictures show (#745), read from the items and facts of an ``hfprop`` source: used by the
graphics page and the pixel box (``render/gfx/hfprop.py``). Hashable, so a picture is drawn again only when it changes.
A source that is not fresh gives only the reason: old values are never shown as current ones. Pure: no Pillow, no
I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

OLD_FEED_H = 12             # the feed changes about every three hours; older than this it is not current any more
MAX_BANDS = 16
QUALITY = {"poor": 0, "fair": 1, "good": 2}
# flux (W/m2) from which the NOAA radio blackout levels R1..R5 begin: M1, M5, X1, X10, X20
R_MARKS = (("R1", 1e-5), ("R2", 5e-5), ("R3", 1e-4), ("R4", 1e-3), ("R5", 2e-3))


@dataclass(frozen=True)
class Vhf:
    name: str
    location: str
    state: str
    open: bool


@dataclass(frozen=True)
class Model:
    reason: str                                 # "" = current data; else why nothing can be said
    sfi: float | None = None
    ssn: float | None = None
    a: float | None = None
    k: float | None = None
    k_night: float | None = None
    xray: str = ""
    flux: float | None = None
    wind: float | None = None
    bz: float | None = None
    muf: float | None = None
    fof2: float | None = None
    protons: float | None = None
    electrons: float | None = None
    geomag: str = ""
    noise: str = ""
    f107: float | None = None                   # the NOAA SWPC figures (option ``swpc``), None without it
    f107_mean90: float | None = None
    f107_forecast: tuple[float, ...] = ()       # the next three days
    goes_xray: str = ""
    goes_peak: str = ""
    drap_mhz: float | None = None
    updated: str = ""                           # the feed's own text
    old_hours: int | None = None                # set when the feed itself stopped changing
    k_level: str = "ok"
    x_level: str = "ok"
    warn_kp: float | None = None
    crit_kp: float | None = None
    warn_xray: str = ""
    crit_xray: str = ""
    bands: tuple[tuple[str, int | None, int | None], ...] = ()     # (group, day, night); 0 poor, 1 fair, 2 good
    vhf: tuple[Vhf, ...] = ()

    @property
    def r_level(self) -> int:
        return 0 if self.flux is None else sum(1 for _, f in R_MARKS if self.flux >= f)


def text(x: Any, limit: int = 40) -> str:
    """Text from the feed on one line, printable characters only."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(x or "")[:4 * limit]).split())[:limit]


def num(x: Any, lo: float = -1e15, hi: float = 1e15) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x) if math.isfinite(x) and lo <= x <= hi else None


def feed_age_hours(updated: str, now: float) -> int | None:
    """Whole hours since the feed's ``13 Jun 2026 1318 GMT``; None when the text has another form."""
    try:
        at = datetime.strptime(updated, "%d %b %Y %H%M GMT").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int((now - at.timestamp()) // 3600)


def _reason(view: Any) -> str:
    if view is None:
        return "source not found"
    if (view.items or view.facts) and not any(i.key.startswith(("solar/", "band/", "vhf/")) for i in view.items):
        return "not an hfprop source"
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None and view.items:
        return ""
    if view.status.last_ok is None and state in ("fresh", "stale"):
        return "waiting for data"
    return {"auth_failed": "the feed refused the request", "failed": "the solar feed cannot be read"}.get(
        state, "data is stale")


def _words(s: str) -> str:
    """``north_america`` -> ``North America``; a word with a digit (``6m``) stays as it is."""
    return " ".join(w if any(c.isdigit() for c in w) else w[:1].upper() + w[1:] for w in s.replace("_", " ").split())


def _vhf(item: Any) -> Vhf:
    lab = item.labels
    name, state = text(lab.get("name"), 24), text(lab.get("state"), 24)
    name = _words(name[4:] if name.lower().startswith("vhf-") else name)
    return Vhf(name, _words(text(lab.get("location"), 24)), state, state.lower() not in ("", "band closed", "no report"))


def model(view: Any, now: float) -> Model:
    """``view``: the hfprop source's ``SourceView`` (None: no such source)."""
    reason = _reason(view)
    if reason:
        return Model(reason=reason)
    f = view.facts
    bands, vhf = [], []
    for it in view.items:
        kind = it.labels.get("kind")
        if kind == "band" and len(bands) < MAX_BANDS:
            bands.append((text(it.title, 12), QUALITY.get(it.labels.get("day", "")),
                          QUALITY.get(it.labels.get("night", ""))))
        elif kind == "vhf" and len(vhf) < MAX_BANDS:
            vhf.append(_vhf(it))

    def level(key: str) -> str:
        it = view.item(key)
        return it.severity.label if it is not None else "ok"

    updated = text(f.get("updated"), 24)
    age = feed_age_hours(updated, now)
    flux = num(f.get("xray_flux"), 1e-12, 1.0)
    return Model(
        reason="", sfi=num(f.get("sfi"), 0, 1000), ssn=num(f.get("ssn"), 0, 1000), a=num(f.get("a"), 0, 400),
        k=num(f.get("k"), 0, 9), k_night=num(f.get("k_night"), 0, 9),
        xray=text(f.get("xray"), 8) if flux is not None else "", flux=flux, wind=num(f.get("solarwind"), 0, 3000),
        bz=num(f.get("bz"), -200, 200), muf=num(f.get("muf"), 0, 100), fof2=num(f.get("fof2"), 0, 100),
        protons=num(f.get("protons"), 0), electrons=num(f.get("electrons"), 0), geomag=text(f.get("geomag"), 20),
        noise=text(f.get("noise"), 12), updated=updated,
        f107=num(f.get("f107"), 0, 1000), f107_mean90=num(f.get("f107_mean90"), 0, 1000),
        f107_forecast=tuple(v for k in (1, 2, 3) if (v := num(f.get(f"f107_forecast_{k}"), 0, 1000)) is not None),
        goes_xray=text(f.get("goes_xray"), 8), goes_peak=text(f.get("goes_xray_peak"), 8),
        drap_mhz=num(f.get("drap_mhz"), 0, 100),
        old_hours=age if age is not None and age >= OLD_FEED_H else None,
        k_level=level("solar/k"), x_level=level("solar/xray"), warn_kp=num(f.get("warn_kp"), 0, 9),
        crit_kp=num(f.get("crit_kp"), 0, 9), warn_xray=text(f.get("warn_xray"), 4),
        crit_xray=text(f.get("crit_xray"), 4), bands=tuple(bands), vhf=tuple(vhf))
