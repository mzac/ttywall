"""Synthetic data for the HF propagation page (#745): a solar feed document with the values of the design pictures,
polled through the real plugin, as a ``SourceView``."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.hfprop import HfPropPlugin, parse_xml

NOW = datetime(2026, 6, 13, 13, 27, tzinfo=timezone.utc).timestamp()
GROUPS = ("80m-40m", "30m-20m", "17m-15m", "12m-10m")
VHF = (("vhf-aurora", "northern_hemi"), ("E-Skip", "europe"), ("E-Skip", "north_america"), ("E-Skip", "europe_6m"),
       ("E-Skip", "europe_4m"))
GOOD = dict(solarflux=168, sunspots=142, aindex=6, kindex=2, kindexnt=3, xray="C2.4", solarwind=382,
            magneticfield=2.1, muf=24.6, fof2="No Report", protonflux=0.42, electonflux=1180, geomagfield="QUIET",
            signalnoise="S1-S2", updated="13 Jun 2026 1318 GMT",
            bands=((1, 2), (2, 2), (2, 1), (2, 0)),
            vhf=("Band Closed", "50MHz ES", "Band Closed", "Band Closed", "Band Closed"))
BLACKOUT = dict(GOOD, solarflux=212, sunspots=188, aindex=48, kindex=6, kindexnt=5, xray="X1.8", solarwind=684,
                magneticfield=-11.4, muf="No Report", protonflux=38, electonflux=9400, geomagfield="MAJ STORM",
                signalnoise="S5-S6", bands=((0, 1), (0, 0), (0, 0), (0, 0)),
                vhf=("Band Open", "Band Closed", "Band Closed", "Band Closed", "Band Closed"))
LIMITS = {"warn_kp": 5, "warn_xray": "M5", "crit_xray": "X1"}


def xml(d: dict) -> str:
    words = ("Poor", "Fair", "Good")
    tags = "".join(f"<{k}>{v}</{k}>" for k, v in d.items() if k not in ("bands", "vhf"))
    bands = "".join(f'<band name="{g}" time="{when}">{words[q[i]]}</band>'
                    for i, when in enumerate(("day", "night")) for g, q in zip(GROUPS, d["bands"]))
    vhf = "".join(f'<phenomenon name="{n}" location="{loc}">{s}</phenomenon>' for (n, loc), s in zip(VHF, d["vhf"]))
    return (f"<solar><solardata>{tags}<calculatedconditions>{bands}</calculatedconditions>"
            f"<calculatedvhfconditions>{vhf}</calculatedvhfconditions></solardata></solar>")


def view(d: dict = GOOD, now: float = NOW, *, limits: dict | None = LIMITS,
         state: SourceState = SourceState.FRESH) -> SourceView:
    plugin = HfPropPlugin(now=lambda: now)
    url = "https://www.hamqsl.com/solarxml.php"
    plugin._last = (now, url, parse_xml(xml(d).encode()))             # the cached answer: nothing is asked

    class Ctx:
        config = dict(limits or {})

    snap = asyncio.run(plugin.poll(Ctx()))  # type: ignore[arg-type]
    return SourceView("hf", snap.items, snap.facts, SourceStatus(state=state, last_ok=now - 60, interval=3600.0), now)
