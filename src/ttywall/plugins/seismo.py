"""seismo plugin: the ground under the building, from a Raspberry Shake's local UDP datacast (docs/plugins/seismo.md).

Read-only in the strictest way: it listens on a UDP port and never sends a packet. Only envelopes and statistics are
kept, in memory (a restart starts an empty drum); the runtime state holds one number per hour of the last week for
"usual at this hour". No severities on purpose: this is a recording, never an earthquake alarm. A silent sensor makes
the source stale, nothing else.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Context, Plugin, Snapshot
import ttywall.plugins._shake as sh
import ttywall.plugins._tempest as tp          # its listen-only UDP endpoint
from ttywall.plugins._common import sanitize
from ttywall.plugins._seismo_widgets import ActivityWidget, TraceWidget

PORT = 8888
USUAL_DAYS = 7
USUAL_NEEDS = 3          # days with this hour before it is called usual


def _address(text: Any) -> Any:
    try:
        a = ipaddress.ip_address(str(text).strip().split("%")[0])
    except ValueError:
        return None
    return getattr(a, "ipv4_mapped", None) or a


class SeismoPlugin(Plugin):
    api = 1
    name = "seismo"
    title = "Seismograph (Raspberry Shake)"
    category = "weather"
    page_scenes = ("seismo",)
    summary = "The ground under the building as a moving line, from a Raspberry Shake's local UDP data."
    keywords = ("seismograph", "raspberry shake", "earthquake", "geophone", "vibration", "ground", "udp", "drum")
    default_interval = 5.0
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": PORT, "title": "UDP port",
                     "description": "The port the device sends its datacast to", "x-ttywall": {"order": 1}},
            "bind": {"type": "string", "maxLength": 64, "default": "0.0.0.0", "title": "Bind address",
                     "description": "Address to listen on; 0.0.0.0 for every interface", "x-ttywall": {"order": 2}},
            "allow_from": {"type": "string", "maxLength": 64, "title": "Only from this address",
                           "description": "IP address of the device (or of a relay); other packets are dropped",
                           "x-ttywall": {"order": 3}},
            "channel": {"type": "string", "pattern": r"^([A-Z][A-Z0-9]{2})?$", "title": "Channel",
                        "description": "For example EHZ; empty takes the vertical one", "x-ttywall": {"order": 4}},
            "filter": {"type": "string", "enum": ["none", "bandpass"], "default": "none", "title": "Filter",
                       "description": "bandpass: 0.7 to 10 Hz, less wind and electrical noise",
                       "x-ttywall": {"order": 5}},
            "counts_per_um_s": {"type": "number", "minimum": 0, "title": "Counts per µm/s",
                                "description": "Sensitivity of your model's geophone channel, from its station "
                                               "metadata; empty shows raw counts", "x-ttywall": {"order": 6}},
            "station": {"type": "string", "maxLength": 24, "title": "Station name",
                        "description": "Shown on the page; the data itself carries no name", "x-ttywall": {"order": 7}},
            "stale_after": {"type": "integer", "minimum": 5, "maximum": 3600, "default": 30, "title": "Silent after (s)",
                            "description": "No packet for this long makes the source stale", "x-ttywall": {"order": 8}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self.recorder = sh.Recorder()
        self.listener: tp.Listener | None = None
        self.allow: Any = None
        self.dropped = 0
        self.heard_at: float | None = None        # our clock, for silence
        self._new = False
        self._shift = 0.0                         # added to the device's times while its clock is off
        self._usual: dict[int, float] = {}        # epoch hour -> RMS in counts
        self._saved_hour = 0

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if options.get("allow_from") and _address(options["allow_from"]) is None:
            return ["allow_from"], "an IP address"
        return None

    def configure(self, ctx: Context) -> None:
        cfg = ctx.config
        self.recorder = sh.Recorder(str(cfg.get("channel") or ""), cfg.get("filter") == "bandpass")
        self.allow = _address(cfg["allow_from"]) if cfg.get("allow_from") else None

    def on_datagram(self, data: bytes, addr: Any = None) -> None:
        if self.allow is not None and (not addr or _address(addr[0]) != self.allow):
            self.dropped += 1
            return
        try:
            channel, t, samples = sh.parse_packet(data)
        except ValueError:
            self.dropped += 1
            return
        now = self._now()
        if abs(t - now) <= 120:
            self._shift = 0.0
        else:       # the device's clock is off: one constant shift, so that late arrivals do not bend the trace
            if abs(t + self._shift - now) > 5:
                self._shift = now - len(samples) / self.recorder.rate - t
            t += self._shift
        if self.recorder.add(channel, t, samples):
            self.heard_at = now
            self._new = True

    # ---- usual at this hour
    @staticmethod
    def _of(ctx: Context) -> str:
        """What the remembered values were measured with; another channel or filter starts anew."""
        return f"{ctx.config.get('channel') or 'auto'}/{ctx.config.get('filter') or 'none'}"

    def _load(self, ctx: Context) -> None:
        d = ctx.load_state()
        if not isinstance(d, dict) or d.get("of") != self._of(ctx):
            return
        try:
            self._usual = {int(k): float(v) for k, v in d.get("hours", {}).items()}
        except (TypeError, ValueError, AttributeError):
            self._usual = {}

    def _remember(self, ctx: Context) -> None:
        """When an hour is over, its RMS is kept for a week."""
        hour = int(self.recorder.last // 3600) * 3600 - 3600
        if hour <= self._saved_hour:
            return
        self._saved_hour = hour
        v = self.recorder.hour_rms(hour)
        if v is None:
            return
        self._usual[hour] = round(v, 2)
        self._usual = {h: x for h, x in self._usual.items() if h > hour - USUAL_DAYS * 86400}
        ctx.save_state({"of": self._of(ctx),
                        "hours": {str(h): x for h, x in self._usual.items()}})

    def usual(self, at: float) -> tuple[float, float] | None:
        """The range of the same clock hour (UTC) on the days before."""
        hour = int(at // 3600) * 3600
        got = [v for h, v in self._usual.items() if h < hour and (hour - h) % 86400 == 0]
        return (min(got), max(got)) if len(got) >= USUAL_NEEDS else None

    # ---- the facts
    def snapshot(self, ctx: Context) -> Snapshot:
        r = self.recorder
        sens = float(ctx.config.get("counts_per_um_s") or 0)
        scale, unit = (sens, "µm/s") if sens > 0 else (1.0, "counts")
        now = r.rms_now()
        rows = r.quarter_rows()
        usual = self.usual(r.last)
        word = ""
        if now is not None:
            if usual:
                word = "busy" if now > usual[1] else "quiet"
            else:                               # without a history: against the quieter part of the last day
                got = sorted((q[1] / q[2]) ** 0.5 for q in rows if q[2])
                if len(got) >= 4:
                    word = "busy" if now > 2.0 * got[len(got) // 5] else "quiet"
        facts = {
            "station": " ".join(sanitize(str(ctx.config.get("station") or "")).split())[:24],
            "channel": r.channel, "rate": r.rate, "last": round(r.last, 2), "unit": unit, "scale": scale,
            "rms": None if now is None else round(now, 2), "word": word, "usual": usual,
            "ground_now": None if now is None else round(now / scale, 3),
            "peak_24h": round(max((q[3] for q in rows), default=0) / scale, 3),
            "quarters": rows, "drum": r.drum(), "live": r.live(), "packets": r.packets, "dropped": self.dropped,
        }
        return Snapshot(facts=facts)

    def step(self, ctx: Context, started: float) -> None:
        """One second of ``run``: publish what is new, or say that the sensor is silent."""
        limit = float(ctx.config.get("stale_after", 30))
        now = self._now()
        if self._new:
            self._new = False
            self._remember(ctx)
            ctx.publish(self.snapshot(ctx))
        elif now - (self.heard_at or started) > limit:
            port = int(ctx.config.get("port", PORT))
            ctx.set_status("stale", f"no data from the sensor on UDP {port}" if self.heard_at else
                           f"no packets received on UDP {port} (is the device's datacast sent to this host and port?)")
        elif self.heard_at:
            ctx.set_status("fresh")               # ``stale_after`` decides, not the store's 3 x interval

    async def run(self, ctx: Context) -> None:
        self.configure(ctx)
        self._load(ctx)
        self.listener = await tp.listen(str(ctx.config.get("bind", "0.0.0.0")), int(ctx.config.get("port", PORT)),
                                        self.on_datagram)
        started = self._now()
        try:
            while True:
                await asyncio.sleep(1.0)
                self.step(ctx, started)
        finally:
            self.listener.close()

    async def test(self, ctx: Context) -> str:
        port = int(ctx.config.get("port", PORT))
        self.configure(ctx)
        listener = await tp.listen(str(ctx.config.get("bind", "0.0.0.0")), port, self.on_datagram)
        try:
            for _ in range(80):
                if self.recorder.packets:
                    break
                await asyncio.sleep(0.1)
        finally:
            listener.close()
        if not self.recorder.packets:
            raise ConnectionError(f"no datacast packet within 8 s on UDP {port} ({self.dropped} dropped); check the "
                                  f"device's datacast settings and the published port")
        return f"receiving channel {self.recorder.channel} on UDP {port}"


SeismoPlugin.widgets = {"trace": TraceWidget, "activity": ActivityWidget}
