"""wspr plugin: WSPR reception reports for a shack wall (docs/plugins/wspr.md).

Read-only, receive-only: one ``GET`` with one ``SELECT`` on the public wspr.live database (ClickHouse over HTTPS,
https://wspr.live/), which holds the spots published at wsprnet.org. It answers both directions at once: who heard the
station and whom it heard. Nothing is uploaded, logged in or transmitted. **The callsign is sent to that service** (it
is in the query), nothing else about the station: the locator stays here and only serves to compute distance and
bearing to the others.

wspr.live allows research and hobby use only as long as the results are free of charge for everyone (no commercial
use), asks that every query be limited by time and band, and limits clients to 20 requests a minute. This plugin asks
once in 15 minutes per callsign, at least a minute between any two requests to one server, and is silent for an hour
after HTTP 429 or 503. The callsign never appears in an error, a log line or a published value.

Spots, widgets, the locator and the request limits are those of the ``pskreporter`` plugin, which this one extends.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from ttywall.plugin_api import Context, Snapshot
from ttywall.plugins.pskreporter import (BY, BandsWidget, Gate, PskReporterPlugin, SpotsWidget, base_call,
                                         snapshot_of, spots_of)

CREDIT = "WSPRnet via wspr.live"
MAX_ROWS = 5000             # the newest spots asked for (LIMIT)
MIN_GAP = 60.0              # seconds between any two requests to one server (wspr.live allows 20 a minute)
# the band column of wspr.rx: every band, so that the query is limited by band as the service asks
BAND_CODES = (-1, 0, 1, 3, 5, 7, 10, 14, 18, 21, 24, 28, 50, 70, 144, 432, 1296)
COLUMNS = ("toUnixTimestamp(time)", "tx_sign", "tx_loc", "rx_sign", "rx_loc", "frequency", "snr")
FIELDS = ("flowStartSeconds", "senderCallsign", "senderLocator", "receiverCallsign", "receiverLocator", "frequency",
          "sNR")  # the same columns by the names ``spots_of`` reads


def query_of(call: str, since: int) -> str:
    """The one ``SELECT``. ``call`` has passed ``parse_callsign`` (letters, digits and '/' only), so it cannot leave
    its quotes; the station's spots also carry prefixes and suffixes (``N0CALL/P``)."""
    mine = base_call(call)
    calls = ", ".join(f"'{c}'" for c in sorted({call, mine}))
    either = " OR ".join(f"{side} IN ({calls}) OR {side} LIKE '{mine}/%'" for side in ("tx_sign", "rx_sign"))
    return (f"SELECT {', '.join(COLUMNS)} FROM wspr.rx WHERE band IN ({', '.join(map(str, BAND_CODES))}) "
            f"AND time >= toDateTime({int(since)}) AND ({either}) ORDER BY time DESC LIMIT {MAX_ROWS} "
            "FORMAT JSONCompact")


def parse_rows(raw: bytes) -> list[dict[str, str]]:
    """The answer's rows as report dicts. Anything that is not a ``JSONCompact`` answer raises ``ValueError``."""
    try:
        rows = json.loads(raw)["data"]
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("unexpected answer from wspr.live") from None
    return [{**{k: str(v)[:40] for k, v in zip(FIELDS, row) if isinstance(v, (str, int, float))}, "mode": "WSPR"}
            for row in rows[:MAX_ROWS] if isinstance(row, list) and len(row) == len(FIELDS)]


class WsprPlugin(PskReporterPlugin):
    name = "wspr"
    title = "WSPR spots (wspr.live)"
    summary = "Where your WSPR signal is heard and whom your station hears, through wspr.live (WSPRnet data)."
    keywords = ("ham", "amateur radio", "wspr", "wsprnet", "wspr.live", "spots", "reception reports", "propagation",
                "beacon", "qrp")
    secrets = {"callsign": "Your callsign (required; write-only, sent to wspr.live in the query)",
               "locator": PskReporterPlugin.secrets["locator"]}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "window": PskReporterPlugin.config_schema["properties"]["window"],
            "url": {"type": "string", "format": "uri", "default": "https://db1.wspr.live", "title": "Database URL",
                    "description": "Change only for a mirror or a test server",
                    "x-ttywall": {"order": 2, "advanced": True}},
        },
    }

    GATE = Gate(min_gap=MIN_GAP)
    SERVICE = "wspr.live"
    DEFAULT_URL = "https://db1.wspr.live"
    PATH = "/"
    _parse = staticmethod(parse_rows)

    def __init__(self, now: Callable[[], float] = time.time, gate: Gate | None = None) -> None:
        super().__init__(now, gate)

    def _request(self, call: str, window: int, now: float) -> tuple[dict[str, str], str]:
        return {"query": query_of(call, int(now) - 60 * window)}, "application/json"

    async def poll(self, ctx: Context) -> Snapshot:
        url, call, here, window = self._settings(ctx)
        reports = await self._fetch(ctx, url, call)
        spots = spots_of(reports, call, here, self._now(), window * 60.0)
        snap = snapshot_of(spots, window, CREDIT)
        facts: dict[str, Any] = dict(snap.facts)
        for s in spots:  # the best report of the station's own signal per band
            if s["direction"] == BY and s["snr"] is not None:
                key = f"snr_best_{s['band']}"
                facts[key] = max(facts.get(key, -100), int(s["snr"]))
        return Snapshot(items=snap.items, facts=facts)


WsprPlugin.widgets = {"spots": SpotsWidget, "bands": BandsWidget}
