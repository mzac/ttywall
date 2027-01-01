"""Synthetic observatory state for the page's tests and the docs pictures: invented equipment, a documentation place
(40 N 0 E), a night in February."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone

from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView
from ttywall.render import obssky as S

NOW = datetime(2027, 2, 10, 22, 48, tzinfo=timezone.utc).timestamp()
RA, DEC, LAT = 11.337, 12.99, 40.0


def lst(t: float) -> float:
    days = t / 86400 + 2440587.5 - 2451545.0
    return (18.697374558 + 24.06570982441908 * days) % 24


def guiding(seed: int = 11, n: int = 280, step: float = 2.0, lost: bool = False) -> dict:
    rnd = random.Random(seed)
    a = d = 0.0
    t, ra, dec, mark = [], [], [], []
    for i in range(n):
        a = a * 0.72 + rnd.gauss(0, 0.34)
        d = d * 0.82 + rnd.gauss(0, 0.21)
        k = i - 180
        bump = 1.9 * math.exp(-k / 6.0) if 0 <= k < 30 else 0.0
        when = -(n - i) * step
        if lost and i > n - 40:
            break
        t.append(round(when))
        ra.append(round(a + bump, 2))
        dec.append(round(d - bump * 0.6, 2))
        mark.append(2 if k == 0 else 1 if 0 < k < 12 else 0)
    return {"guide.unit": "arcsec", "guide.state": "star lost" if lost else "guiding", "guide.settling": False,
            "guide.rms_ra": 0.45, "guide.rms_dec": 0.34, "guide.rms_total": 0.57, "guide.samples": 268,
            "guide.dithers": 1, "guide.star_lost": 40 if lost else 0, "guide.history_t": t, "guide.history_ra": ra,
            "guide.history_dec": dec, "guide.history_mark": mark, **({"guide.lost_for_s": 80} if lost else {})}


def mount(state: str = "tracking", t: float = NOW, ra: float = RA, dec: float = DEC) -> dict:
    h = (lst(t) - ra + 12) % 24 - 12
    alt, az = S.altaz(h, dec, LAT)
    out = {"mount.connected": True, "mount.state": state, "mount.ra": ra, "mount.dec": dec, "mount.alt": round(alt, 2),
           "mount.az": round(az, 2), "mount.pier_side": "west", "mount.tracking_rate": "sidereal"}
    if state == "tracking":
        out.update({"mount.hour_angle": round(h, 3), "mount.meridian_in_s": round(-h * 3600 * 0.99727)})
    return out


EQUIPMENT = {
    "camera.connected": True, "camera.state": "exposing", "camera.ccd_temperature": -10.0, "camera.cooler_on": True,
    "camera.cooler_power": 46.0, "camera.set_temperature": -10.0, "focuser.connected": True, "focuser.position": 12480.0,
    "focuser.temperature": 2.8, "filter.connected": True, "filter.name": "L", "filter.position": 0,
    "rotator.connected": True, "rotator.position": 112.5, "dome.connected": True, "dome.shutter": "open",
    "safe": True, "switches.names": ["dew heater", "power 12 V"], "switches.values": [40.0, 12.3],
    "switches.on_off": [0, 0],
}
SEQUENCE = {
    "target.name": "M 66", "target.note": "Leo Triplet · galaxy in Leo", "sequence.name": "M 66 · LRGB + Hα",
    "sequence.exposure": 25, "sequence.total": 97, "sequence.filter": "L", "sequence.elapsed_s": 182,
    "sequence.exposure_s": 300, "sequence.ends_at": NOW + 4 * 3600 + 840, "sequence.filters": ["L", "R", "G", "B", "Hα"],
    "sequence.done": [24, 0, 0, 0, 0], "sequence.planned": [40, 15, 15, 15, 12], "sequence.seconds": [300] * 5,
}
FRAME = {
    "frame.hfr": 2.14, "frame.stars": 412, "frame.background": 1240, "frame.filter": "L", "frame.exposure_s": 300,
    "frame.at": NOW - 240,
    "frame.hfr_history": [2.42, 2.38, 2.3, 2.33, 2.25, 2.21, 2.24, 2.18, 2.2, 2.16, 2.22, 2.6, 2.19, 2.15, 2.17, 2.12,
                          2.16, 2.13, 2.1, 2.15, 2.12, 2.16, 2.11, 2.14],
}


def view(state: str = "tracking", now: float = NOW, *, alpaca: str | None = "ok", phd2: str | None = "ok",
         full: bool = False, items: tuple = (), extra: dict | None = None, lost: bool = False,
         status: SourceState = SourceState.FRESH) -> SourceView:
    f: dict = {}
    if alpaca:
        f["adapters.alpaca"] = alpaca
        if alpaca == "ok":
            f.update(mount(state, now))
            f.update(EQUIPMENT)
    if phd2:
        f["adapters.phd2"] = phd2
        if phd2 == "ok":
            f.update(guiding(lost=lost))
    if full:
        f.update(SEQUENCE)
        f.update(FRAME)
    f.update(extra or {})
    its = list(items)
    for name, up, title in (("alpaca", alpaca, "Alpaca server"), ("phd2", phd2, "PHD2")):
        if up == "down":
            its.append(Item(f"adapter/{name}", title, Severity.UNKNOWN, "not reachable"))
    return SourceView("obs1", tuple(its), f, SourceStatus(status, now - 3), now)


def unsafe() -> SourceView:
    return view(items=(Item("safety/monitor", "safety monitor", Severity.CRIT, "not safe"),),
                extra={"safe": False, "dome.shutter": "closing"})


def not_guiding() -> SourceView:
    return view(lost=True, items=(Item("guiding/star", "guide star", Severity.WARN, "star lost"),))


STATES = {
    "tracking": lambda: view(),
    "full": lambda: view(full=True),
    "slewing": lambda: view("slewing"),
    "parked": lambda: view("parked", phd2="ok", extra={"guide.state": "stopped", "dome.shutter": "closed",
                                                       "camera.cooler_on": False, "camera.state": "idle",
                                                       "camera.ccd_temperature": 4.0}),
    "not-guiding": not_guiding,
    "unsafe": unsafe,
    "lost-alpaca": lambda: view(alpaca="down"),
    "lost-phd2": lambda: view(phd2="down"),
    "alpaca-only": lambda: view(phd2=None),
    "phd2-only": lambda: view(alpaca=None),
}


def sky_view(now: float = NOW, status: SourceState = SourceState.FRESH) -> SourceView:
    """A ``sky`` source for the same night and place: the Moon, two planets and the target the mount points at."""
    dots = []
    for name, kind, ra, dec in (("Moon", "moon", 5.9, 24.0), ("Jupiter", "planet", 10.2, 12.6),
                                ("Mars", "planet", 8.4, 22.1), ("M 66", "target", 11.337, 12.99)):
        alt, az = S.altaz((lst(now) - ra + 12) % 24 - 12, dec, LAT)
        if alt > 0:
            dots.append({"name": name, "kind": kind, "alt": round(alt), "az": round(az) % 360, "ra": round(ra * 15, 1),
                         "dec": dec})
    facts = {"night_start": int(now - 40000), "sky": dots,
             "targets": [{"id": "M 66", "name": "Leo Triplet", "type": "galaxy", "const": "Leo"}]}
    return SourceView("sky1", (), facts, SourceStatus(status, now - 20), now)
