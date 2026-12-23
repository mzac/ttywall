"""starlink plugin: the local status of a Starlink dish (docs/plugins/starlink.md).

Read-only: one gRPC-Web ``POST`` per poll to ``<url>/SpaceX.API.Device.Device/Handle`` carrying a ``get_status``
request (that is how gRPC calls are made; the plugin sends nothing else, never reboot, stow or any other request).
The dish needs no account. The protobuf messages are read by the small reader in ``_grpcweb`` (no gRPC library).
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
import ttywall.plugins._grpcweb as pb
from ttywall.plugins._common import (C_DIM, C_GREEN, C_RED, C_WHITE, C_YELLOW, V_SPARK, ProblemsWidget,
                                     Tile, draw_tiles, fmt_age, notice, read_capped, spark)
from ttywall.plugins._starlink_box import PixelStatus

PATH = "/SpaceX.API.Device.Device/Handle"
MAX_BODY = 1024 * 1024
RING = 120  # samples kept at least (memory only); more for a short interval, so they span the last hour
RING_MAX = 720
HISTORY = (("down", "down_mbps"), ("up", "up_mbps"), ("latency", "latency_ms"), ("loss", "loss_pct"))
OUTAGE_KEEP = 24 * 3600.0
OUTAGE_MAX = 200
BUCKETS = 24

# Field numbers of SpaceX.API.Device (the community-documented dish.proto). Kept in one place: when a firmware
# moves a field, this table and the fake server in the tests are all that change. A field found with another wire
# type than expected is read as absent (and named by Test), so one moved field does not fail the whole source.
REQ_GET_STATUS = 1004
RESP_DISH_STATUS = 2004
ST_DEVICE_INFO, ST_DEVICE_STATE, ST_STATE = 1, 2, 1000
ST_DROP_RATE, ST_OBSTRUCTION, ST_ALERTS = 1003, 1004, 1005
ST_DOWN, ST_UP, ST_LATENCY, ST_OUTAGE = 1007, 1008, 1009, 1014
INFO_HW, INFO_SW = 2, 3
DEV_UPTIME = 1
OBS_FRACTION, OBS_CURRENT = 1, 5
OUT_CAUSE, OUT_START, OUT_DURATION = 1, 2, 3

STATES = {1: "connected", 2: "searching", 3: "booting"}
OUTAGE_CAUSES = {1: "booting", 2: "stowed", 3: "thermal shutdown", 4: "no schedule", 5: "no satellites",
                 6: "obstructed", 7: "no downlink", 8: "no pings"}
ALERTS = {1: "motors_stuck", 2: "thermal_throttle", 3: "thermal_shutdown", 4: "mast_not_near_vertical",
          5: "unexpected_location", 6: "slow_ethernet_speeds", 7: "roaming", 8: "install_pending"}
ALERT_TEXT = {"motors_stuck": "motors stuck", "thermal_throttle": "thermal throttling",
              "thermal_shutdown": "thermal shutdown", "mast_not_near_vertical": "mast not vertical",
              "unexpected_location": "unexpected location", "slow_ethernet_speeds": "slow Ethernet link",
              "roaming": "roaming", "install_pending": "software update pending"}
INFO_ALERTS = {"install_pending", "roaming"}  # not faults: severity key `update`

SEVERITY_DEFAULTS = {"disconnected": "crit", "booting": "warn", "obstruction": "warn", "loss": "warn",
                     "latency": "warn", "alert": "warn", "update": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]


class StarlinkPlugin(Plugin):
    api = 1
    name = "starlink"
    title = "Starlink dish"
    category = "network"
    page_scenes = ("starlink",)
    summary = "Link state, throughput, latency, obstruction and outages of a Starlink dish."
    keywords = ("satellite", "internet", "dish", "isp")
    default_interval = 30.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": "http://192.168.100.1:9201", "title": "Dish URL",
                    "description": "gRPC-Web endpoint of the dish: http://<dish address>:9201 (the plugin adds the path)",
                    "x-ttywall": {"order": 1}},
            "obstruction_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 5,
                                 "title": "Obstruction warning",
                                 "description": "Share of the sky that is blocked, at or above which it is a problem. 0 turns it off",
                                 "x-ttywall": {"order": 2, "unit": "%"}},
            "loss_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 5, "title": "Packet loss warning",
                          "description": "Current ping drop rate at or above which it is a problem. 0 turns it off",
                          "x-ttywall": {"order": 3, "unit": "%"}},
            "latency_warn": {"type": "number", "minimum": 0, "title": "Latency warning",
                             "description": "Ping latency to the satellite network at or above which it is a problem. Empty: not judged",
                             "x-ttywall": {"order": 4, "unit": "ms"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        # one entry per poll in every series (None: no value), and when it was: one time axis for all of them
        self._ring: dict[str, list[float | None]] = {k: [] for k in ("at", "down", "up", "latency", "loss")}
        self._outages: list[dict[str, Any]] | None = None  # loaded from the saved state on the first poll
        self._unread: set[str] = set()  # fields present with an unexpected wire type in the last answer

    def _rd(self, fn: Callable[..., Any], msg: dict[int, list[Any]] | None, field: int, name: str) -> Any:
        """``fn(msg, field)``, with a field of another wire type read as absent (and remembered for Test)."""
        if msg is None:
            return None
        try:
            return fn(msg, field)
        except pb.WireTypeError:
            self._unread.add(name)
            return None

    # ---- the call ----------------------------------------------------------------------------------------------

    async def _status(self, ctx: Context) -> dict[int, list[Any]]:
        base = str(ctx.config.get("url") or "http://192.168.100.1:9201").rstrip("/")
        body = pb.frame(pb.encode_message({REQ_GET_STATUS: b""}))  # the only request this plugin ever builds
        headers = {"Content-Type": "application/grpc-web+proto", "Accept": "application/grpc-web+proto",
                   "X-Grpc-Web": "1"}
        async with ctx.http().request("POST", base + PATH, data=body, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"the dish refused the request (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"the dish answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the dish answer")
            header_status = r.headers.get("grpc-status")
        msgs, trailers = pb.unframe(raw)
        code = trailers.get("grpc-status", header_status)
        if code not in (None, "0"):
            hint = {"12": " (this firmware does not offer that call)", "7": " (permission denied)",
                    "16": " (not signed in)"}.get(code, "")
            raise ValueError(f"the dish answered gRPC status {code}{hint}")
        if not msgs:
            raise ValueError("the dish sent no message")
        resp = pb.sub(pb.parse(msgs[0]), RESP_DISH_STATUS)
        if resp is None:
            raise ValueError("the dish answer has no status (unexpected protocol version)")
        return resp

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        try:
            st = await self._status(ctx)
        except Exception:
            self._sample(ctx, self._now(), {})  # a poll without an answer is a gap, not a shorter hour
            raise
        try:
            return self._build(ctx, sev, st)
        except (KeyError, TypeError, ValueError, OverflowError) as e:
            raise ValueError(f"unexpected answer from the dish ({type(e).__name__}: {e})"[:160]) from None

    # ---- the answer --------------------------------------------------------------------------------------------

    def _build(self, ctx: Context, sev: Mapping[str, str], st: dict[int, list[Any]]) -> Snapshot:
        now = self._now()
        self._unread = set()
        rd = self._rd
        info = rd(pb.sub, st, ST_DEVICE_INFO, "device_info") or {}
        dev = rd(pb.sub, st, ST_DEVICE_STATE, "device_state") or {}
        obs = rd(pb.sub, st, ST_OBSTRUCTION, "obstruction_stats")
        alerts = rd(pb.sub, st, ST_ALERTS, "alerts") or {}
        down, up, lat, drop = (rd(pb.f32, st, f, n) for f, n in ((ST_DOWN, "downlink_throughput_bps"),
                                                                  (ST_UP, "uplink_throughput_bps"),
                                                                  (ST_LATENCY, "pop_ping_latency_ms"),
                                                                  (ST_DROP_RATE, "pop_ping_drop_rate")))
        outage = rd(pb.sub, st, ST_OUTAGE, "outage")
        cause_n = rd(pb.u64, outage, OUT_CAUSE, "outage.cause")
        code = rd(pb.u64, st, ST_STATE, "state")
        if cause_n:  # current firmware reports no state, only the outage in progress (none = connected)
            state = "booting" if cause_n == 1 else "searching"
        elif code is not None:  # older firmware: the state enum
            state = STATES.get(code, "unknown")
        elif lat is not None or down is not None or drop is not None:
            state = "connected"
        else:
            raise ValueError("the status has no state")
        facts: dict[str, Any] = {"state": state, "hardware": "", "software": ""}
        for key, field in (("hardware", INFO_HW), ("software", INFO_SW)):
            vals = info.get(field)
            if vals and vals[-1][0] == pb.LEN:
                facts[key] = vals[-1][1].decode("utf-8", "replace")[:40]
        uptime = rd(pb.u64, dev, DEV_UPTIME, "device_state.uptime_s")
        if uptime is not None:
            facts["uptime"] = float(uptime)
        if down is not None:
            facts["down_mbps"] = round(down / 1e6, 2)
        if up is not None:
            facts["up_mbps"] = round(up / 1e6, 2)
        if lat is not None:
            facts["latency_ms"] = round(lat, 1)
        if drop is not None:
            facts["loss_pct"] = round(drop * 100, 2)
        frac = None
        if obs is not None:
            frac = rd(pb.f32, obs, OBS_FRACTION, "obstruction_stats.fraction_obstructed")
            if frac is not None:
                facts["obstruction_pct"] = round(frac * 100, 2)
            facts["obstructed_now"] = bool(rd(pb.boolean, obs, OBS_CURRENT, "obstruction_stats.currently_obstructed"))
        active = [n for f, n in ALERTS.items() if rd(pb.boolean, alerts, f, f"alerts.{n}")]
        facts["alerts"] = active
        self._sample(ctx, now, facts)
        facts.update({f"history_{k}": list(v) for k, v in self._ring.items()})
        facts["interval"] = float(ctx.interval)
        # what the graphics page needs to draw the limits and the current outage
        facts["obstruction_warn"] = float(ctx.config.get("obstruction_warn", 5))
        facts["loss_warn"] = float(ctx.config.get("loss_warn", 5))
        facts["latency_warn"] = float(ctx.config.get("latency_warn") or 0)
        facts["cause"] = ""

        items: list[Item] = []
        if state == "connected":
            items.append(Item("link", "link", Severity.OK, "connected", labels={"kind": "link"}))
        else:
            why = OUTAGE_CAUSES.get(cause_n or 0, "")
            why = "" if why == state else why
            facts["cause"] = why
            if outage and cause_n:
                facts["outage_now"] = round((rd(pb.u64, outage, OUT_DURATION, "outage.duration_ns") or 0) / 1e9, 1)
            s = sev["booting"] if state == "booting" else sev["disconnected"]
            items.append(Item("link", "link", Severity.parse(s), f"{state}" + (f": {why}" if why else ""),
                              since=now, labels={"kind": "link"}))
        warn_o = float(ctx.config.get("obstruction_warn", 5))
        if frac is not None:
            bad = warn_o > 0 and frac * 100 >= warn_o
            items.append(Item("obstruction", "obstruction", Severity.parse(sev["obstruction"]) if bad else Severity.OK,
                              f"{frac * 100:.1f}% of the sky blocked" + (f" (limit {warn_o:g}%)" if bad else ""),
                              labels={"kind": "obstruction"}))
        warn_l = float(ctx.config.get("loss_warn", 5))
        if drop is not None:
            bad = warn_l > 0 and drop * 100 >= warn_l
            items.append(Item("loss", "packet loss", Severity.parse(sev["loss"]) if bad else Severity.OK,
                              f"{drop * 100:.1f}% of pings lost" + (f" (limit {warn_l:g}%)" if bad else ""),
                              labels={"kind": "loss"}))
        warn_t = ctx.config.get("latency_warn")
        if lat is not None and warn_t:
            bad = lat >= float(warn_t)
            items.append(Item("latency", "latency", Severity.parse(sev["latency"]) if bad else Severity.OK,
                              f"{lat:.0f} ms" + (f" (limit {float(warn_t):g} ms)" if bad else ""),
                              labels={"kind": "latency"}))
        for a in active:
            s = sev["update"] if a in INFO_ALERTS else sev["alert"]
            if a == "thermal_shutdown" and "alert" not in (ctx.config.get("severity") or {}):
                s = "crit"
            items.append(Item(f"alert/{a}", ALERT_TEXT[a], Severity.parse(s), "dish alert", since=now,
                              labels={"kind": "alert"}))
        facts["outages"] = self._record_outage(ctx, outage, cause_n, now)
        facts["outages_24h"] = len(facts["outages"])
        facts["outage_seconds_24h"] = round(sum(o["dur"] for o in facts["outages"]), 1)
        facts["strip"] = (f"{facts['down_mbps']:.0f}/{facts.get('up_mbps') or 0:.0f} Mbit/s"
                          if state == "connected" and "down_mbps" in facts else state)
        return Snapshot(items=tuple(items), facts=facts)

    def _sample(self, ctx: Context, now: float, facts: Mapping[str, Any]) -> None:
        keep = min(RING_MAX, max(RING, math.ceil(3600.0 / max(1.0, float(ctx.interval)))))
        for key, fact in (("at", ""), *HISTORY):
            v = round(now, 1) if key == "at" else facts.get(fact)
            self._ring[key] = (self._ring[key] + [v])[-keep:]

    def _record_outage(self, ctx: Context, outage: dict[int, list[Any]] | None, cause_n: int | None,
                       now: float) -> list[dict[str, Any]]:
        """Outages the plugin has seen in the last 24 h (the dish reports only the current one here); kept in the
        runtime state so a restart does not forget them."""
        if self._outages is None:
            saved = ctx.load_state()
            raw = saved.get("outages") if isinstance(saved, dict) else None
            self._outages = []
            for o in raw if isinstance(raw, list) else []:
                try:
                    self._outages.append({"k": [int(o["k"][0]), int(o["k"][1])], "at": float(o["at"]),
                                          "dur": float(o["dur"]), "cause": str(o["cause"])[:20]})
                except (KeyError, TypeError, ValueError, IndexError):
                    continue
        before = [dict(o) for o in self._outages]
        if outage and cause_n:
            start_ns = self._rd(pb.u64, outage, OUT_START, "outage.start_timestamp_ns") or 0
            dur = (self._rd(pb.u64, outage, OUT_DURATION, "outage.duration_ns") or 0) / 1e9
            key = [cause_n, start_ns]
            if start_ns:
                cur = next((o for o in self._outages if o["k"] == key), None)
            else:  # no start time: the same outage if it began at about the same moment
                cur = next((o for o in self._outages if o["k"][0] == cause_n and abs(o["at"] - (now - dur)) < 90), None)
            if cur is None:
                self._outages.append({"k": key, "at": now - dur, "dur": dur,
                                      "cause": OUTAGE_CAUSES.get(cause_n, "unknown")})
            else:
                cur["dur"] = max(cur["dur"], dur)
        self._outages = [o for o in self._outages if o["at"] + o["dur"] >= now - OUTAGE_KEEP][-OUTAGE_MAX:]
        if self._outages != before:
            ctx.save_state({"outages": self._outages})
        return [{"at": o["at"], "dur": o["dur"], "cause": o["cause"]} for o in self._outages]

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        f = snap.facts
        sw = f" (software {f['software']})" if f.get("software") else ""
        odd = f"; fields not understood (firmware differs?): {', '.join(sorted(self._unread))}" if self._unread else ""
        return f"connected to the dish{sw}; link {f['state']}{odd}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _uptime(seconds: float) -> str:
    return fmt_age(seconds)


def _item_fg(view: SourceView, key: str) -> int:
    """Tile colour from the item's severity (so the tile agrees with the configured limit)."""
    it = view.item(key)
    sev = it.severity if it else Severity.OK
    return C_RED if sev is Severity.CRIT else C_YELLOW if sev is Severity.WARN else C_WHITE


class StatusWidget(PixelStatus):
    """KPI tiles (state, down, up, latency, loss, obstruction) and, when there is room, sparklines. ``pixels``: on a
    graphics display whose client shows pixel boxes it is a picture (``plugins/_starlink_box.py``)."""

    options_schema: dict[str, Any] = {"type": "object", "properties": {
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "state" not in f:
            notice(canvas, view, "no data")
            return
        ok = f["state"] == "connected"
        tiles = [Tile("link", f["state"].upper(), C_GREEN if ok else C_RED,
                      f"up {_uptime(f['uptime'])}" if f.get("uptime") else "")]
        if "down_mbps" in f:
            tiles.append(Tile("down", f"{f['down_mbps']:g} Mb/s", C_WHITE, ""))
        if "up_mbps" in f:
            tiles.append(Tile("up", f"{f['up_mbps']:g} Mb/s", C_WHITE, ""))
        if "latency_ms" in f:
            tiles.append(Tile("latency", f"{f['latency_ms']:g} ms", C_WHITE, ""))
        if "loss_pct" in f:
            tiles.append(Tile("loss", f"{f['loss_pct']:g}%", _item_fg(view, "loss"), ""))
        if "obstruction_pct" in f:
            tiles.append(Tile("obstructed", f"{f['obstruction_pct']:g}%", _item_fg(view, "obstruction"), ""))
        tile_w = 14 if canvas.w < 60 else 18
        rows = -(-len(tiles) // max(1, canvas.w // tile_w)) * 3
        if rows > canvas.h:  # too small for tiles: three compact lines
            self._compact(canvas, f, ok)
            return
        draw_tiles(canvas.sub(0, 0, canvas.w, rows), tiles, tile_w)
        for n, (name, key, fg, unit) in enumerate((("down", "history_down", V_SPARK, "Mb/s"),
                                                  ("up", "history_up", C_GREEN, "Mb/s"),
                                                  ("ping", "history_latency", C_YELLOW, "ms"))):
            y = rows + 1 + n
            vals = [v for v in f.get(key) or [] if v is not None]
            if y >= canvas.h or not vals:
                continue
            canvas.text_ellipsis(0, y, name, 5, C_DIM)
            spark(canvas, 5, y, max(0, canvas.w - 5 - 10), vals, fg, unit=unit)
            canvas.text_ellipsis(max(5, canvas.w - 9), y, f"{vals[-1]:g} {unit}".rjust(9), 9, C_WHITE)

    @staticmethod
    def _compact(canvas: Canvas, f: Mapping[str, Any], ok: bool) -> None:
        up = f" up {_uptime(f['uptime'])}" if f.get("uptime") else ""
        lines = [(f"{f['state'].upper()}{up}", C_GREEN if ok else C_RED),
                 (f"down {f.get('down_mbps', '-')}  up {f.get('up_mbps', '-')} Mb/s", C_WHITE),
                 (f"ping {f.get('latency_ms', '-')} ms  loss {f.get('loss_pct', '-')}%", C_WHITE),
                 (f"obstructed {f.get('obstruction_pct', '-')}%", C_WHITE)]
        for y, (text, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, text, canvas.w, fg, bold=y == 0)


class OutagesWidget:
    """The last 24 hours as one bar (one cell per slice, red where the link was down) and the latest outages."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "outages" not in f:
            notice(canvas, view, "no data")
            return
        outs = f["outages"]
        n = f["outages_24h"]
        canvas.text_ellipsis(0, 0, f"{n} outage{'s' if n != 1 else ''} in 24 h"
                             + (f", {fmt_age(f['outage_seconds_24h'])} down" if n else ""), canvas.w,
                             C_RED if n else C_GREEN)
        if canvas.h < 2:
            return
        w = max(0, canvas.w - 4)
        if w >= 8:
            span = 24 * 3600.0
            down = [0.0] * w
            slot = span / w
            t0 = view.now - span
            for o in outs:
                a, b = max(o["at"], t0), min(o["at"] + max(o["dur"], 1.0), view.now)
                for i in range(max(0, int((a - t0) / slot)), min(w, int((b - t0) / slot) + 1)):
                    lo, hi = t0 + i * slot, t0 + (i + 1) * slot
                    down[i] += max(0.0, min(b, hi) - max(a, lo))
            canvas.text_ellipsis(0, 1, "24h", 3, C_DIM)
            levels = canvas.glyphs.spark
            for i, d in enumerate(down):
                if d <= 0:
                    canvas.text(4 + i, 1, canvas.glyphs.shades[1] if len(canvas.glyphs.shades) > 1 else ".", C_DIM)
                else:
                    half = (len(levels) - 1) // 2  # any outage is clearly visible, a long one fills the cell
                    k = half + int(min(1.0, d / slot) * (len(levels) - 1 - half))
                    canvas.text(4 + i, 1, levels[min(len(levels) - 1, k)], C_RED)
            if canvas.h > 2:
                canvas.text_ellipsis(4, 2, "-24h", 4, C_DIM)
                canvas.text_ellipsis(max(8, canvas.w - 3), 2, "now", 3, C_DIM)
        for y, o in enumerate(sorted(outs, key=lambda o: -o["at"])[: max(0, canvas.h - 4)], start=4):
            canvas.text_ellipsis(0, y, f"{fmt_age(view.now - o['at'])} ago  {fmt_age(o['dur'])}  {o['cause']}",
                                 canvas.w, C_YELLOW)


StarlinkPlugin.widgets = {"status": StatusWidget, "outages": OutagesWidget, "problems": ProblemsWidget}

StatusWidget.size_hints = SizeHints((28, 6), (60, 12), None, "both")
OutagesWidget.size_hints = SizeHints((32, 3), (60, 8), None, "both")
