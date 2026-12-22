"""The day history of the energy sources (#743): 5-minute means kept for two days, saved in the plugin state, correct
after a restart, at midnight and at a clock change. Synthetic data only."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from ttywall.core.state import Item, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import Snapshot
from ttywall.plugins._energy_day import KEEP, STEP, DayRecorder
from ttywall.render import energymodel as EM

T0 = 1_781_309_100.0        # a bucket boundary
BERLIN = ZoneInfo("Europe/Berlin")


class Ctx:
    def __init__(self) -> None:
        self.saved, self.saves = None, 0

    def load_state(self):
        return json.loads(self.saved) if self.saved else None

    def save_state(self, data) -> None:
        self.saved, self.saves = json.dumps(data), self.saves + 1


def snap(pv=1000.0, **more):
    return Snapshot(items=[], facts={"has_data": 1, "pv_w": pv, "pv_kw": pv / 1000, **more})


class Clock:
    t = T0

    def __call__(self):
        return self.t


def points(s, name="day.pv"):
    return next(x.points for x in s.series if x.name == name)


def test_means_per_bucket_and_a_restart():
    ctx, clock = Ctx(), Clock()
    rec = DayRecorder(clock)
    for i, w in enumerate((1000.0, 2000.0, 3000.0)):
        clock.t = T0 + i * 10
        out = rec.attach(ctx, snap(w), "fronius")
    assert points(out) == ((T0, 2000.0),) and out.facts["source_type"] == "fronius"
    assert ctx.saves == 1                           # not on every poll
    clock.t = T0 + 70
    rec.attach(ctx, snap(2000.0), "fronius")
    assert ctx.saves == 2
    clock.t = T0 + STEP
    out = rec.attach(ctx, snap(500.0), "fronius")
    assert points(out) == ((T0, 2000.0), (T0 + STEP, 500.0)) and ctx.saves == 3
    again = DayRecorder(clock)                      # restart: the history is back, also before there is current data
    out = again.attach(ctx, Snapshot(items=[], facts={"has_data": 0}), "fronius")
    assert points(out) == ((T0, 2000.0), (T0 + STEP, 500.0)) and "source_type" not in out.facts
    clock.t += 10
    assert points(again.attach(ctx, snap(1500.0), "fronius"))[-1] == (T0 + STEP, 1000.0)


def test_bounded_two_days_clock_set_back_and_bad_state():
    ctx, clock = Ctx(), Clock()
    rec = DayRecorder(clock)
    for i in range(KEEP + 100):
        clock.t = T0 + i * STEP
        out = rec.attach(ctx, snap(12345.6, load_w=23456.7, grid_w=-34567.8, battery_w=-4567.8, grid_ok=1), "energy")
    assert len(points(out)) == KEEP and len(ctx.saved) < 40_000
    clock.t -= 3600                                 # the clock was wrong and is set back: nothing from the "future"
    out = rec.attach(ctx, snap(), "energy")
    assert points(out)[-1][0] <= clock.t
    ctx.saved = json.dumps({"v": 1, "rows": [["x"], [1, 2], None], "since": "never"})
    assert not DayRecorder(clock).attach(ctx, Snapshot(items=[], facts={}), "energy").series
    ctx.saved = json.dumps({"v": 1, "rows": 5})
    assert not DayRecorder(clock).attach(ctx, Snapshot(items=[], facts={}), "energy").series


def test_outage_since_survives_a_restart():
    ctx, clock = Ctx(), Clock()
    rec = DayRecorder(clock)
    rec.attach(ctx, snap(grid_ok=1), "energy")
    clock.t += 20
    out = rec.attach(ctx, snap(grid_ok=0), "energy")
    assert out.facts["outage_since"] == T0 + 20 and points(out, "day.outage") == ((T0, 1.0),)
    clock.t += 20
    out = DayRecorder(clock).attach(ctx, snap(grid_ok=0), "energy")
    assert out.facts["outage_since"] == T0 + 20
    clock.t += STEP
    out = rec.attach(ctx, snap(grid_ok=1), "energy")
    assert "outage_since" not in out.facts and points(out, "day.outage")[-1][1] == 0.0


def day_of(when: datetime, start: datetime):
    """A view with one point every 5 minutes from ``start`` to ``when``, read at ``when``."""
    ctx, clock = Ctx(), Clock()
    rec = DayRecorder(clock)
    t = start.timestamp()
    while t <= when.timestamp():
        clock.t = t
        out = rec.attach(ctx, snap(), "energy")
        t += STEP
    view = SourceView("e", (Item("x", "x", 0, ""),), out.facts,
                      SourceStatus(state=SourceState.FRESH, last_ok=when.timestamp()), when.timestamp(),
                      series={s.name: s for s in out.series})
    return EM.read(view, when.timestamp(), tz="Europe/Berlin").day


def test_midnight_starts_a_new_curve():
    d = day_of(datetime(2026, 6, 14, 0, 2, tzinfo=BERLIN), datetime(2026, 6, 13, tzinfo=BERLIN))
    assert [len(s) for s in d.pv] == [1] and d.now < 0.01
    assert len(d.yesterday) == 1 and len(d.yesterday[0]) == 288


def test_clock_change_days():
    spring = day_of(datetime(2026, 3, 29, 12, 0, tzinfo=BERLIN), datetime(2026, 3, 28, tzinfo=BERLIN))
    assert [label for _, label in spring.hours][:3] == ["00", "03", "06"]
    assert abs(spring.hours[1][0] - 2 / 23) < 1e-4 and abs(spring.now - 11 / 23) < 1e-4       # no 02:00 to 03:00
    autumn = day_of(datetime(2026, 10, 25, 12, 0, tzinfo=BERLIN), datetime(2026, 10, 24, tzinfo=BERLIN))
    assert abs(autumn.hours[1][0] - 4 / 25) < 1e-4 and abs(autumn.now - 13 / 25) < 1e-4
    xs = [x for seg in autumn.pv for x, _ in seg]
    assert len(autumn.pv) == 1 and xs == sorted(xs) and len(xs) == 13 * 12 + 1                # the repeated hour once each
    after = day_of(datetime(2026, 3, 30, 9, 0, tzinfo=BERLIN), datetime(2026, 3, 29, tzinfo=BERLIN))
    assert [x for seg in after.yesterday for x, _ in seg] == sorted(x for seg in after.yesterday for x, _ in seg)
