"""printer3d plugin: a 3D printer's job and temperatures from Moonraker (Klipper) or OctoPrint (docs/plugins/printer3d.md).

Read-only. Moonraker: with ``live`` (default) a websocket (``/websocket``) on which only the two JSON-RPC methods of
``WS_METHODS`` are ever sent (``server.info``, ``printer.objects.subscribe``; the latter only asks to be told about
changes), else, and whenever the websocket cannot be used, ``GET /server/info`` and ``GET /printer/objects/query``
(print_stats, display_status, virtual_sdcard, the heaters, webhooks). OctoPrint: ``GET /api/job`` and
``/api/printer``. It never sends G-code and never pauses, resumes, cancels or starts a print.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, ProblemsWidget, bar,
                                     fmt_age, meter_row, notice, read_capped)

SEVERITY_DEFAULTS = {"paused": "warn", "error": "warn", "shutdown": "crit", "finished": "info", "offline": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
BACKENDS = ["moonraker", "octoprint"]
STATES = ("idle", "printing", "paused", "finished", "cancelled", "error", "shutdown", "offline")
MAX_ENDPOINT = 1024 * 1024  # bytes read from one answer (or one websocket message)
OBJECTS = ("print_stats", "display_status", "virtual_sdcard", "extruder", "heater_bed", "webhooks")
# everything that may ever be sent on the websocket: anything else (printer.gcode.script, printer.print.*) is refused
WS_METHODS = frozenset({"server.info", "printer.objects.subscribe"})
WS_TIMEOUT = 10.0       # seconds to connect and to answer a request
LIVE_RETRY = 60.0       # polling this long after the websocket failed, then it is tried again
LIVE_MIN_GAP = 2.0      # temperature updates are published at most this often; a state change at once


class AnswerError(ValueError):
    """An answer that is not JSON or too large (its message is kept as is: ``poll`` rewrites only shape errors)."""


def _text(v: Any, n: int = 60) -> str:
    """Text from the printer is untrusted: printable characters only, shortened."""
    return "".join(c for c in str(v) if c.isprintable())[:n]


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError("number expected")
    return float(v)


def _obj(v: Any, what: str) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise ValueError(f"{what}: object expected")
    return v


def fmt_left(seconds: float) -> str:
    s = max(0, int(seconds))
    if s >= 86400:
        return f"{s // 86400}d{s % 86400 // 3600:02d}h"
    if s >= 3600:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m"
    return f"{s}s"


class Printer3dPlugin(Plugin):
    api = 1
    name = "printer3d"
    title = "3D printer"
    category = "home"
    summary = "Print job, progress, time left and temperatures from Moonraker (Klipper) or OctoPrint."
    keywords = ("3d printing", "klipper", "moonraker", "octoprint", "fluidd", "mainsail", "filament")
    default_interval = 15.0
    secrets = {"api_key": "API key (Moonraker: only when it is not a trusted client; OctoPrint: required, an application "
                          "key or the global key)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "backend": {"enum": BACKENDS, "default": "moonraker", "title": "Software",
                        "description": "moonraker (Klipper: Fluidd, Mainsail) or octoprint", "x-ttywall": {"order": 1}},
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "Base URL, e.g. http://printer.example.com (Moonraker) or "
                                   "http://octopi.example.com (OctoPrint)", "x-ttywall": {"order": 2}},
            "name": {"type": "string", "maxLength": 40, "title": "Printer name",
                     "description": "Shown on the widgets and in problems. Empty: 'printer'", "x-ttywall": {"order": 3}},
            "show_filename": {"type": "boolean", "default": True, "title": "Show the file name",
                              "description": "Show the name of the file being printed on the widgets",
                              "x-ttywall": {"order": 4}},
            "live": {"type": "boolean", "default": True, "title": "Live updates (Moonraker)",
                     "description": "Subscribe to changes over Moonraker's websocket (read-only); polling is used "
                                    "when that does not work", "x-ttywall": {"order": 5}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each printer state means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    # ---- transport ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, *, params: Mapping[str, str] | None = None,
                   ok: tuple[int, ...] = (200,), what: str = "printer") -> tuple[int, Any]:
        key = ctx.secret("api_key", required=ctx.config.get("backend") == "octoprint")
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Accept": "application/json"}
        if key:
            headers["X-Api-Key"] = key
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"{what} rejected the API key (HTTP {r.status}); check the key"
                                if key else f"{what} wants an API key (HTTP {r.status}); set the api_key secret")
            if r.status not in ok:
                raise ConnectionError(f"{what} answered HTTP {r.status} for {path}")
            if r.status == 409:
                return r.status, None
            try:
                body = json.loads(await read_capped(r, MAX_ENDPOINT, f"{what}'s answer for {path}"))
            except ValueError as e:
                raise AnswerError(str(e) if "too large" in str(e) else f"{what} answered non-JSON for {path}") from None
        return r.status, body

    # ---- polling -----------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        octo = ctx.config.get("backend") == "octoprint"
        try:
            data = await (self._octoprint(ctx) if octo else self._moonraker(ctx))
            return self._snapshot(ctx, sev, data, octo)
        except AnswerError:
            raise
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from {'OctoPrint' if octo else 'Moonraker'} ({type(e).__name__})") from None

    @staticmethod
    def _klippy_down(info: Any) -> dict[str, Any] | None:
        """None when Klipper is ready, else the data that says why there is nothing to query."""
        res = _obj(info, "server info")
        kstate = str(res.get("klippy_state") or "ready").lower()
        if not res.get("klippy_connected", True) and kstate == "ready":
            kstate = "disconnected"
        if kstate == "ready":
            return None
        state = "shutdown" if kstate in ("shutdown", "error") else "offline"
        return {"state": state, "message": f"Klipper {kstate}"}

    async def _moonraker(self, ctx: Context) -> dict[str, Any]:
        _, info = await self._get(ctx, "/server/info", what="Moonraker")
        down = self._klippy_down(_obj(info, "server info").get("result"))
        if down:  # Klipper is not up: the object query would fail
            return down
        _, body = await self._get(ctx, "/printer/objects/query", what="Moonraker", params={k: "" for k in OBJECTS})
        return self._printer_data(_obj(_obj(_obj(body, "answer").get("result"), "result").get("status"), "status"))

    def _printer_data(self, st: Mapping[str, Any]) -> dict[str, Any]:
        ps = _obj(st.get("print_stats") or {}, "print_stats")
        raw = str(ps.get("state") or "standby").lower()
        web = _obj(st.get("webhooks") or {}, "webhooks")
        wstate = str(web.get("state") or "ready").lower()
        state = {"standby": "idle", "printing": "printing", "paused": "paused", "complete": "finished",
                 "cancelled": "cancelled", "error": "error"}.get(raw, "idle")
        message = _text(ps.get("message") or "")
        if wstate in ("shutdown", "error"):
            state, message = "shutdown", _text(web.get("state_message") or f"Klipper {wstate}")
        prog = None
        for obj, field in (("display_status", "progress"), ("virtual_sdcard", "progress")):
            v = _num(_obj(st.get(obj) or {}, obj).get(field))
            if v is not None:
                prog = v * 100.0
                break
        elapsed = _num(ps.get("print_duration"))
        left = None
        if state in ("printing", "paused") and prog and prog >= 1 and elapsed:
            left = max(0.0, elapsed * (100.0 - prog) / prog)
        if state == "idle":
            prog = None  # the last print's progress stays in display_status/virtual_sdcard
        info_ = _obj(ps.get("info") or {}, "info")
        layer, total = _num(info_.get("current_layer")), _num(info_.get("total_layer"))

        def heater(name: str) -> tuple[float | None, float | None]:
            h = _obj(st.get(name) or {}, name)
            return _num(h.get("temperature")), _num(h.get("target"))

        nozzle, nozzle_t = heater("extruder")
        bed, bed_t = heater("heater_bed")
        return {"state": state, "message": message, "file": _text(ps.get("filename") or ""), "progress": prog,
                "elapsed": elapsed, "left": left, "layer": layer, "layers": total, "nozzle": nozzle,
                "nozzle_target": nozzle_t, "bed": bed, "bed_target": bed_t}

    # ---- websocket (Moonraker) ---------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        live = ctx.config.get("backend") != "octoprint" and ctx.config.get("live", True)
        loop = asyncio.get_running_loop()
        retry_at = 0.0
        while True:
            if live and loop.time() >= retry_at:
                try:
                    await self._live(ctx)  # returns only by raising
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError, KeyError, TypeError,
                        AttributeError):
                    # not reachable, refused or odd: polling says what is wrong (auth failed, failed) or works
                    retry_at = loop.time() + LIVE_RETRY
            ctx.publish(await self.poll(ctx))
            await asyncio.sleep(ctx.interval)

    @staticmethod
    async def _send(ws: aiohttp.ClientWebSocketResponse, ident: int, method: str, params: Any = None) -> None:
        if method not in WS_METHODS:
            raise RuntimeError(f"{method} is not a read method")
        msg = {"jsonrpc": "2.0", "method": method, "id": ident}
        if params is not None:
            msg["params"] = params
        await ws.send_json(msg)

    async def _live(self, ctx: Context) -> None:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        key = ctx.secret("api_key")
        url = f"{str(ctx.config['url']).rstrip('/')}/websocket"
        loop = asyncio.get_running_loop()
        ws = await asyncio.wait_for(ctx.http().ws_connect(url, headers={"X-Api-Key": key} if key else {},
                                                          max_msg_size=MAX_ENDPOINT, heartbeat=30.0), WS_TIMEOUT)
        try:
            status: dict[str, dict[str, Any]] = {}
            down: dict[str, Any] | None = None
            pending: dict[int, tuple[str, float]] = {}  # request id -> (method, when it was sent)
            ident = 0
            next_info = 0.0
            published_at, published_key, dirty = -1e9, None, False
            subscribed = confirmed = False

            async def call(method: str, params: Any = None) -> None:
                nonlocal ident
                ident += 1
                pending[ident] = (method, loop.time())
                await self._send(ws, ident, method, params)

            while True:
                now = loop.time()
                if any(now - sent > WS_TIMEOUT for _, sent in pending.values()):
                    raise ConnectionError("Moonraker did not answer on the websocket")
                if now >= next_info:  # proves the link and Klipper's state; keeps the source fresh
                    next_info = now + ctx.interval
                    await call("server.info")
                wait = min(1.0, max(0.05, next_info - now))
                try:
                    msg = await ws.receive(timeout=wait)
                except asyncio.TimeoutError:
                    msg = None
                if msg is not None:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise ConnectionError("Moonraker closed the websocket")
                    doc = _obj(json.loads(msg.data), "message")
                    method, sent = pending.pop(doc.get("id"), ("", 0.0)) if "id" in doc else ("", 0.0)
                    if method:
                        if "error" in doc:
                            raise ConnectionError(f"Moonraker refused {method}")
                        result = _obj(doc.get("result"), "result")
                        if method == "server.info":
                            down = self._klippy_down(result)
                            if down:
                                subscribed, status = False, {}
                                confirmed = dirty = True
                            elif not subscribed:
                                subscribed = True
                                await call("printer.objects.subscribe", {"objects": {k: None for k in OBJECTS}})
                            else:
                                confirmed = dirty = True
                        else:
                            status = {k: dict(_obj(v, k)) for k, v in _obj(result.get("status"), "status").items()
                                      if k in OBJECTS}
                            confirmed = dirty = True
                    elif doc.get("method") == "notify_status_update" and status:
                        diff = _obj((doc.get("params") or [None])[0], "update")
                        for k in OBJECTS:
                            if k in diff:
                                status.setdefault(k, {}).update(_obj(diff[k], k))
                                dirty = True
                    elif str(doc.get("method") or "").startswith("notify_klippy_"):
                        subscribed, status, next_info = False, {}, 0.0  # Klipper restarts drop subscriptions
                if not dirty or not confirmed or not (down or status):
                    continue
                data = down or self._printer_data(status)
                key_ = (data["state"], data.get("message"), data.get("file"))
                if key_ != published_key or loop.time() - published_at >= min(LIVE_MIN_GAP, ctx.interval):
                    snap = self._snapshot(ctx, sev, data, False)
                    ctx.publish(Snapshot(items=snap.items, facts={**snap.facts, "live": True}))
                    published_at, published_key, dirty = loop.time(), key_, False
        finally:
            await ws.close()

    async def _octoprint(self, ctx: Context) -> dict[str, Any]:
        _, job = await self._get(ctx, "/api/job", what="OctoPrint")
        job = _obj(job, "job")
        if "state" not in job:
            raise ValueError("job state missing")
        status, printer = await self._get(ctx, "/api/printer", ok=(200, 409), what="OctoPrint")  # 409: not connected
        text = str(job.get("state") or "").lower()
        flags = _obj(_obj(printer or {}, "printer").get("state") or {}, "state").get("flags") or {}
        flags = _obj(flags, "flags")
        prog = _obj(job.get("progress") or {}, "progress")
        done = _num(prog.get("completion"))
        left = _num(prog.get("printTimeLeft"))
        if flags.get("error") or text.startswith("error") or "after error" in text:
            state = "error"
        elif status == 409 or flags.get("closedOrError") or text.startswith("offline") or "opening" in text:
            state = "offline"
        elif flags.get("paused") or flags.get("pausing") or text.startswith("paus"):
            state = "paused"
        elif flags.get("printing") or flags.get("finishing") or flags.get("cancelling") or text in (
                "printing", "finishing", "starting", "cancelling"):
            state = "printing"
        elif done is not None and done >= 100.0:
            state = "finished"
        else:
            state = "idle"
        temps = _obj(_obj(printer or {}, "printer").get("temperature") or {}, "temperature")

        def heater(name: str) -> tuple[float | None, float | None]:
            h = _obj(temps.get(name) or {}, name)
            return _num(h.get("actual")), _num(h.get("target"))

        nozzle, nozzle_t = heater("tool0")
        bed, bed_t = heater("bed")
        file_ = _obj(_obj(job.get("job") or {}, "job").get("file") or {}, "file")
        return {"state": state, "message": "", "file": _text(file_.get("display") or file_.get("name") or ""),
                "progress": done if state != "idle" else None, "elapsed": _num(prog.get("printTime")),
                "left": left if state in ("printing", "paused") else None, "layer": None, "layers": None,
                "nozzle": nozzle, "nozzle_target": nozzle_t, "bed": bed, "bed_target": bed_t}

    def _snapshot(self, ctx: Context, sev: Mapping[str, str], d: Mapping[str, Any], octo: bool) -> Snapshot:
        state = d["state"]
        name = _text(ctx.config.get("name") or "printer", 40) or "printer"
        prog = d.get("progress")
        if prog is not None:
            prog = round(min(100.0, max(0.0, prog)), 1)
        left = d.get("left")
        facts: dict[str, Any] = {
            "backend": "octoprint" if octo else "moonraker", "state": state, "printing": state == "printing",
            "name": name, "progress": prog, "time_left": None if left is None else int(left),
            "eta": None if left is None else round(self._now() + left),
            "elapsed": None if d.get("elapsed") is None else int(d["elapsed"]), "file": d.get("file") or "",
            "layer": None if d.get("layer") is None else int(d["layer"]),
            "layers": None if d.get("layers") is None else int(d["layers"]),
            "nozzle": d.get("nozzle"), "nozzle_target": d.get("nozzle_target"),
            "bed": d.get("bed"), "bed_target": d.get("bed_target"),
            "message": d.get("message") or "",
            "show_filename": bool(ctx.config.get("show_filename", True)), "live": False,
        }
        parts = [state]
        if state in ("printing", "paused") and prog is not None:
            parts = [f"{prog:.0f}%"] + ([f"{fmt_left(left)} left"] if left is not None else [])
        elif state == "idle" and d.get("nozzle") is not None:
            parts = [f"idle {d['nozzle']:.0f}/{d.get('bed') or 0:.0f}C"]
        facts["strip"] = " ".join(parts)
        mapped = {"paused": "paused", "error": "error", "shutdown": "shutdown", "finished": "finished",
                  "offline": "offline"}.get(state)
        severity = Severity.parse(sev[mapped]) if mapped else Severity.OK
        detail = {"printing": f"printing {prog:.0f}%" if prog is not None else "printing",
                  "paused": "print paused", "finished": "print finished", "cancelled": "print cancelled",
                  "error": "printer error", "shutdown": "printer shut down", "offline": "printer not connected",
                  "idle": "idle"}[state]
        if d.get("message") and state in ("error", "shutdown", "offline"):
            detail += ": " + d["message"]
        item = Item("printer", name, severity, detail, labels={"kind": "printer", "state": state})
        return Snapshot(items=(item,), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        f = snap.facts
        return f"connected; {f['backend']}, state {f['state']}" + (f", {f['progress']:g}%" if f["progress"] is not None else "")


# ---- widgets ---------------------------------------------------------------------------------------------------

STATE_FG = {"printing": C_CYAN, "paused": C_YELLOW, "error": C_RED, "shutdown": C_RED, "finished": C_GREEN,
            "cancelled": C_GREY, "idle": C_WHITE, "offline": C_GREY}


def _temp_text(actual: Any, target: Any) -> str:
    if actual is None:
        return "-"
    return f"{actual:.0f}/{target:.0f}C" if target else f"{actual:.0f}C"


def _temp_fg(actual: Any, target: Any) -> int:
    if actual is None or not target:
        return C_WHITE
    return C_GREEN if abs(actual - target) <= max(3.0, 0.03 * target) else C_YELLOW


def _temp_fraction(actual: Any, target: Any) -> float:
    if actual is None:
        return 0.0
    return actual / target if target else min(1.0, actual / 300.0)


def _left(view: SourceView) -> float | None:
    eta = view.facts.get("eta")
    if eta is None or view.facts.get("state") != "printing":
        t = view.facts.get("time_left")
        return None if t is None else float(t)
    return max(0.0, float(eta) - view.now)  # counts down between polls


class JobWidget:
    """State and file, a progress bar with the time left, the layer, and nozzle and bed temperatures."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "state" not in f:
            notice(canvas, view, "no data")
            return
        state = f["state"]
        fg = STATE_FG.get(state, C_WHITE)
        head = state.upper()
        canvas.text_ellipsis(0, 0, head, min(len(head), canvas.w), fg, bold=state in ("error", "shutdown", "paused"))
        if f.get("show_filename") and f.get("file") and canvas.w > len(head) + 3:
            canvas.text_ellipsis(len(head) + 2, 0, f["file"], canvas.w - len(head) - 2, C_WHITE)
        y = 1
        if f.get("message") and state in ("error", "shutdown", "offline") and canvas.h > 2:
            canvas.text_ellipsis(0, y, f["message"], canvas.w, fg)
            y += 1
        prog = f.get("progress")
        if state in ("printing", "paused", "finished") and prog is not None and canvas.h > 1:
            meter_row(canvas, y, "", prog / 100.0, f"{prog:.0f}%", fg if state != "printing" else C_GREEN, 0, 4)
            y += 1
            bits = []
            left = _left(view)
            if left is not None:
                bits.append(f"{fmt_left(left)} left")
            elif state == "finished" and f.get("elapsed") is not None:
                bits.append(f"took {fmt_left(f['elapsed'])}")
            if f.get("layer") is not None and f.get("layers"):
                bits.append(f"layer {f['layer']}/{f['layers']}")
            if bits and y < canvas.h:
                canvas.text_ellipsis(0, y, "  ".join(bits), canvas.w, C_GREY)
                y += 1
        if y < canvas.h - 1 and canvas.h >= 6:
            y += 1
        label_w = 6
        for label, a, t in (("nozzle", f.get("nozzle"), f.get("nozzle_target")), ("bed", f.get("bed"), f.get("bed_target"))):
            if y >= canvas.h:
                break
            meter_row(canvas, y, label, _temp_fraction(a, t), _temp_text(a, t), _temp_fg(a, t), label_w, 8)
            y += 1


class TileWidget:
    """Compact: one line of state and progress, one with the temperatures; a bar when there is room."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "state" not in f:
            notice(canvas, view, "no data")
            return
        state = f["state"]
        fg = STATE_FG.get(state, C_WHITE)
        title = f.get("name") or "printer"
        canvas.text_ellipsis(0, 0, title, canvas.w, C_DIM)
        if canvas.h < 2:
            return
        text = state.upper()
        if f.get("progress") is not None and state in ("printing", "paused", "finished"):
            text += f" {f['progress']:.0f}%"
        left = _left(view)
        if left is not None:
            text += f" {fmt_left(left)}"
        canvas.text_ellipsis(0, 1, text, canvas.w, fg, bold=state in ("error", "shutdown", "paused"))
        y = 2
        if canvas.h > 3 and f.get("progress") is not None and state in ("printing", "paused"):
            bar(canvas, 0, y, canvas.w, f["progress"] / 100.0, C_GREEN)
            y += 1
        if y < canvas.h:
            canvas.text_ellipsis(0, y, f"N {_temp_text(f.get('nozzle'), f.get('nozzle_target'))}  "
                                       f"B {_temp_text(f.get('bed'), f.get('bed_target'))}", canvas.w, C_WHITE)
        if view.age is not None and view.status.state.value != "fresh" and y + 1 < canvas.h:
            canvas.text_ellipsis(0, y + 1, f"data {fmt_age(view.age)} old", canvas.w, C_GREY)


Printer3dPlugin.widgets = {"job": JobWidget, "tile": TileWidget, "problems": ProblemsWidget}

# page editor sizes in characters (docs/plugins.md, size_hints)
JobWidget.size_hints = SizeHints((30, 5), (44, 8), (100, 14), "both")
TileWidget.size_hints = SizeHints((20, 3), (28, 5), (60, 8), "both")
