"""A listener for the PHD2 event server (docs/plugins/observatory.md), for the ``observatory`` plugin.

Listen only: the connection is opened, lines are read, and **nothing is ever written** to it. PHD2 sends its state
when a client connects and then one event per line, so no request is needed. What would need one (the pixel scale,
the exposure time) is left out.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections import deque
from typing import Any, Callable

LINE_LIMIT = 64 * 1024
CONNECT_S = 10.0
IDLE_S = 300.0  # nothing at all for this long: connect again (a dead connection looks the same as an idle PHD2)
GUIDING_S = 90.0  # guiding sends a step per exposure
SETTLE_MAX_S = 180.0  # a dither that never says it settled
MAX_SAMPLES = 4000
RETRY_S = (2.0, 5.0, 10.0, 30.0)

OK, SETTLING, DITHER = 0, 1, 2  # the mark of a sample
STATES = ("Stopped", "Selected", "Calibrating", "Guiding", "LostLock", "Paused", "Looping")
EVENT_STATE = {"GuideStep": "Guiding", "StartGuiding": "Guiding", "Resumed": "Guiding", "Paused": "Paused",
               "StartCalibration": "Calibrating", "Calibrating": "Calibrating", "LoopingExposures": "Looping",
               "LoopingExposuresStopped": "Stopped", "GuidingStopped": "Stopped", "CalibrationFailed": "Stopped",
               "StarLost": "LostLock"}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return float(v) if math.isfinite(v) else None
    except OverflowError:
        return None


class Guiding:
    """What the events of one PHD2 add up to. ``now`` is our clock (PHD2's may differ from ours)."""

    def __init__(self, now: Callable[[], float], window: float = 600.0) -> None:
        self.now = now
        self.window = window
        self.state: str | None = None
        self.samples: deque[tuple[float, float, float, int]] = deque(maxlen=MAX_SAMPLES)  # t, ra px, dec px, mark
        self.dithers: deque[float] = deque(maxlen=1000)
        self.losses: deque[float] = deque(maxlen=MAX_SAMPLES)
        self.lost_since: float | None = None
        self.settling_since: float | None = None
        self.dithered = False
        self.alert = ""

    def disconnected(self) -> None:
        """The state is unknown now; what was measured stays (it ages out of the window)."""
        self.state = None
        self.lost_since = self.settling_since = None
        self.dithered = False

    def handle(self, event: dict[str, Any]) -> None:
        name, t = event.get("Event"), self.now()
        if not isinstance(name, str):
            return
        if name == "AppState":
            state = event.get("State")
            self.state = state if state in STATES else None
        elif name in EVENT_STATE:
            self.state = EVENT_STATE[name]
        if name == "StarLost":
            self.losses.append(t)
            if self.lost_since is None:
                self.lost_since = t
        elif self.state != "LostLock":
            self.lost_since = None
        if self.state == "LostLock" and self.lost_since is None:  # connected while the star was already lost
            self.lost_since = t
        if name == "GuidingDithered":
            self.dithers.append(t)
            self.settling_since, self.dithered = t, True
        elif name in ("SettleBegin", "Settling"):
            if self.settling_since is None or name == "SettleBegin":
                self.settling_since = t
        elif name in ("SettleDone", "GuidingStopped"):
            self.settling_since, self.dithered = None, False
        elif name == "GuideStep":
            ra, dec = _num(event.get("RADistanceRaw")), _num(event.get("DECDistanceRaw"))
            if self.settling_since is not None and t - self.settling_since > SETTLE_MAX_S:
                self.settling_since = None
            if ra is not None and dec is not None:
                mark = DITHER if self.dithered else SETTLING if self.settling_since is not None else OK
                self.samples.append((t, ra, dec, mark))
                self.dithered = False
        elif name == "Alert" and event.get("Type") in ("warning", "error"):
            msg = str(event.get("Msg") or "")
            self.alert = "".join(c if c.isprintable() else " " for c in msg).strip()[:80]
        elif name == "StartGuiding":
            self.alert = ""
        self.prune()

    def prune(self) -> None:
        low = self.now() - self.window
        while self.samples and self.samples[0][0] < low:
            self.samples.popleft()
        for q in (self.dithers, self.losses):
            while q and q[0] < low:
                q.popleft()

    def rms(self) -> tuple[float, float, float, int] | None:
        """(RA, Dec, total, samples) in pixels over the window, without settling and dither frames; the standard
        deviation around the mean, as PHD2 shows it."""
        use = [(ra, dec) for _, ra, dec, mark in self.samples if mark == OK]
        if len(use) < 2:
            return None
        out = []
        for i in (0, 1):
            mean = sum(u[i] for u in use) / len(use)
            out.append(math.sqrt(sum((u[i] - mean) ** 2 for u in use) / len(use)))
        return out[0], out[1], math.hypot(*out), len(use)


class Listener:
    """Keeps one PHD2 connection open and feeds ``guiding``. ``up`` while events arrive; ``ready`` is set after the
    first attempt succeeded or failed."""

    def __init__(self, host: str, port: int, guiding: Guiding, log: logging.Logger | logging.LoggerAdapter) -> None:
        self.host, self.port, self.guiding, self.log = host, port, guiding, log
        self.up = False
        self.error = "no answer from PHD2 yet"
        self.ready = asyncio.Event()

    async def run(self) -> None:
        tries = 0
        while True:
            writer = None
            greeted = False
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port, limit=LINE_LIMIT), CONNECT_S)
                while True:
                    wait = CONNECT_S if not greeted else GUIDING_S if self.guiding.state == "Guiding" else IDLE_S
                    try:
                        line = await asyncio.wait_for(reader.readline(), wait)
                    except TimeoutError:
                        if greeted:
                            break  # quiet for long: connect again; a host that is gone then fails to connect
                        raise ConnectionError("PHD2 sent nothing") from None
                    if not line.endswith(b"\n"):
                        raise ConnectionError("PHD2 closed the connection")
                    try:
                        event = json.loads(line)
                        if not isinstance(event, dict):
                            raise ValueError
                    except (ValueError, RecursionError):
                        raise ValueError("PHD2 sent a line that is not a JSON object") from None
                    self.guiding.handle(event)
                    if not greeted and event.get("Event") == "AppState":
                        greeted, self.up, self.error, tries = True, True, "", 0
                        self.ready.set()
                    elif not greeted and "Event" not in event:
                        raise ValueError("this is not a PHD2 event server")
                continue
            except (OSError, ValueError, TimeoutError) as e:
                self.up = False
                self.error = (str(e) if isinstance(e, (ConnectionError, ValueError)) and str(e)
                              else f"cannot reach PHD2 ({type(e).__name__})")[:120]
                self.guiding.disconnected()
                self.ready.set()
                self.log.debug("PHD2: %s", self.error)
            finally:
                if writer is not None:
                    writer.close()
            await asyncio.sleep(RETRY_S[min(tries, len(RETRY_S) - 1)])
            tries += 1
