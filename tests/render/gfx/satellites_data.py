"""Synthetic data for the satellites page (#744): invented circular orbits under real catalogue names, computed with the
plugin's own orbit maths for a made-up observer at 0 N 0 E, as a ``SourceView``."""
from __future__ import annotations

from functools import lru_cache

from tests.plugins.fakes.celestrak import T0, omm
from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView
from ttywall.plugins import _orbit as orb
from ttywall.plugins.satellites import TRACK_RECOMPUTE_S, SatellitesPlugin

OBSERVER = orb.Observer(0.0, 0.0)
NAMES = (("ISS (ZARYA)", 25544, 51.6, 30.0, 10.0, 15.5), ("METEOR-M2 3", 57166, 98.8, 100.0, 80.0, 14.2),
         ("SO-50", 27607, 64.6, 160.0, 150.0, 14.8), ("AO-91", 43017, 97.7, 220.0, 220.0, 14.9),
         ("NOAA 19", 33591, 99.2, 280.0, 290.0, 14.1), ("CSS (TIANHE)", 48274, 41.5, 340.0, 350.0, 15.6))


def sats(n: int = 6, many: int = 0) -> list[orb.Sat]:
    out = [orb.sat_from_omm(omm(name, norad, inc, raan, anom, mm)) for name, norad, inc, raan, anom, mm in NAMES[:n]]
    out += [orb.sat_from_omm(omm(f"EXAMPLE SATELLITE {i}", 70000 + i, 55.0 + i % 40, (i * 37) % 360, (i * 71) % 360,
                                 14.0 + (i % 7) * 0.2)) for i in range(many)]
    return out


@lru_cache(maxsize=1)
def pass_time() -> float:
    """A moment early in a high pass of the first satellite."""
    for p in orb.find_passes(sats(1)[0], OBSERVER, T0, 72, 45.0, 1):
        return float(int(p.rise + (p.set - p.rise) * 0.35))
    raise AssertionError("no high pass")


NOW = pass_time()


def view(now: float = NOW, *, n: int = 6, many: int = 0, quiet: bool = False, stale: bool = False,
         error: bool = False, location: bool = True, state: SourceState = SourceState.FRESH) -> SourceView:
    """``quiet``: a moment with nothing above the horizon, two satellites, stale element sets and a failed refresh."""
    if quiet:
        n, stale, error = 2, True, True
    all_sats = sats(n, many)
    obs = OBSERVER if location else None
    if quiet:
        while any((orb.elevation(s, now, OBSERVER) or 0) > -5 for s in all_sats):
            now += 300
    rows, items, passes, tracks = [], [], [], []
    for s in all_sats:
        f = orb.fix(s, now, obs)
        row = {"norad": s.norad, "name": s.name, "lat": round(f.lat, 1), "lon": round(f.lon, 1),
               "alt": round(f.alt_km), "speed": round(f.speed_kms, 2), "sunlit": f.sunlit}
        if obs:
            row.update(az=round(f.az), el=round(f.el), range=round(f.range_km), above=f.el > 0)
            passes += orb.find_passes(s, obs, now, 24, 10.0, 3)
        rows.append(row)
        t0, step, points = orb.ground_track(s, now - now % TRACK_RECOMPUTE_S, TRACK_RECOMPUTE_S)
        tracks.append({"norad": s.norad, "period": round(orb.period_s(s)), "t0": t0, "step": step, "points": points})
    facts = {"tracked": len(all_sats), "sats": rows, "tracks": tracks, "above": sum(bool(r.get("above")) for r in rows),
             "no_location": obs is None, "elements_age_days": 9.4 if stale else 0.6, "min_elevation": 10.0,
             "hours": 24.0, "max_passes": 500, "stale_days": 7.0}
    if obs:
        facts["passes"] = [SatellitesPlugin._pass_fact(p) for p in sorted(passes, key=lambda p: p.rise) if p.set > now]
    if stale:
        items.append(Item("elements/stale", "Element sets", Severity.WARN, "old",
                          labels={"kind": "elements", "age_days": "9.4"}))
    if error:
        facts.update(refresh_error="CelesTrak (group stations) answered HTTP 503", refresh_tried=int(now) - 2280,
                     refresh_retry_s=3600)
    return SourceView("sky", tuple(items), facts, SourceStatus(state=state, last_ok=now - 4, interval=10.0), now)
