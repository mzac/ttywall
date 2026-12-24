"""Synthetic data for the ``skycast`` boxes (#896): an invented forecast through the plugin's own facts, the evening of
10 February 2027, times in UTC."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.skycast import SkycastPlugin


def when(day: int = 10, hour: int = 16, minute: int = 40) -> float:
    return datetime(2027, 2, day, hour, minute, tzinfo=timezone.utc).timestamp()


NOW = when()
# from 16:00, hour by hour; the three nights differ: clear then cloud, cloudy then clearing, mostly good
CLOUD = ([35, 30, 20, 10, 5, 5, 5, 5, 10, 10, 15, 20, 35, 55, 70, 60] + [80] * 8
         + [90, 85, 80, 70, 65, 50, 40, 25, 15, 10, 10, 5, 10, 20, 25, 25] + [40] * 8
         + [20, 15, 10, 10, 5, 0, 0, 5, 5, 10, 10, 15, 20, 20, 25, 30])
ARCSEC = [8, 7, 7, 6, 6, 5, 5, 5, 5, 6, 6, 6, 7, 7, 8, 8]
TRANSP = [5, 5, 4, 4, 2, 2, 2, 2, 2, 3, 3, 3, 4, 5, 5, 5]
WIND = [14, 12, 9, 7, 6, 5, 5, 4, 4, 5, 6, 6, 8, 10, 12, 23]
MARGIN = [7.0, 6.0, 4.8, 3.9, 3.2, 2.7, 2.2, 1.9, 1.6, 1.3, 1.1, 0.9, 0.8, 0.7, 0.7, 0.9]


def view(now: float = NOW, *, seeing: bool = True, age: int = 22 * 60, state: SourceState = SourceState.FRESH,
         hours: int = 96, **options) -> SourceView:
    first = int(when(10, 16, 0))
    main, see = {}, {}
    for i in range(min(hours, 96)):
        t, k = first + i * 3600, i % 24 % 16
        cloud = CLOUD[i % len(CLOUD)]
        main[str(t)] = [cloud, 5, 10, cloud, 4.0, 4.0 - MARGIN[k], 74, WIND[k], WIND[k] + 8, 90 + 4 * (i % 24)]
        see[str(t)] = [ARCSEC[k], TRANSP[k]]
    saved = {"main": {"at": int(now - age), "rows": main}, "aod": {}}
    cfg = {"name": "Example Hill", "timezone": "UTC", **options}
    if seeing:
        cfg["seeing"] = "7timer"
        saved["seeing"] = {"from": "7timer", "at": int(now - age), "rows": see}
    facts = dict(SkycastPlugin()._snapshot(cfg, 0.0, saved, now).facts)
    return SourceView("cast", (), facts, SourceStatus(state, now - age, None, 3600), now)
