"""State store: items, facts, source freshness, problems, acknowledge, mute.

The store is the single source of truth read by renderers, MQTT and HTTP.
All methods are synchronous and cheap; call them from the event loop thread.
Time comes from an injectable ``clock`` (epoch seconds, ``time.time`` by
default) so tests can drive ack expiry, mute and flash decay.

Problem keys: a problem is identified store-wide by ``Problem.key``, which is
``"<source_id>|<item.key>"`` (synthetic source problems use the item key
``"__source__"``). Pass ``Problem.key`` back to ``ack()``.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import math
import os
import time
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping

from ttywall.core import backups as BK
from ttywall.core.backups import BackupPolicy
from ttywall.core.severity import Severity, is_problem, worst

log = logging.getLogger(__name__)

SOURCE_ITEM_KEY = "__source__"


_NO_FACTS: Mapping[str, Any] = MappingProxyType({})
_NO_SERIES: Mapping[str, Any] = MappingProxyType({})


def _freeze(m: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return MappingProxyType(dict(m or {}))


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    severity: Severity = Severity.OK
    detail: str = ""
    since: float | None = None  # epoch; the store fills it when None
    upstream_ack: bool = False
    labels: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "labels", _freeze(self.labels))


MAX_SERIES = 32            # series one source may hold
MAX_SERIES_POINTS = 2000   # points of one series (the newest are kept)
TL_HEARTBEAT = 120.0     # runtime state saved at least this often while an incident is open (#133, < timeline.RESTART_GAP)


@dataclass(frozen=True)
class Series:
    """A bounded time series a source publishes next to its items and facts (plugin API 1.8): ``name`` (unique in
    the source, e.g. ``wan.rx``), ``unit`` (``bit/s``, ``ms``, ``%``, free text up to 16 characters) and ``points``,
    ``(epoch seconds, value)`` in time order. Longer than ``MAX_SERIES_POINTS`` keeps the newest; points that are not
    finite numbers are dropped."""

    name: str
    unit: str = ""
    points: tuple[tuple[float, float], ...] = ()

    def __post_init__(self) -> None:
        pts = []
        for p in self.points:
            try:
                t, v = float(p[0]), float(p[1])
            except (TypeError, ValueError, IndexError):
                continue
            if t == t and v == v and abs(v) != float("inf"):
                pts.append((t, v))
        pts.sort(key=lambda p: p[0])
        object.__setattr__(self, "name", str(self.name)[:64])
        object.__setattr__(self, "unit", str(self.unit)[:16])
        object.__setattr__(self, "points", tuple(pts[-MAX_SERIES_POINTS:]))


@dataclass(frozen=True)
class Snapshot:
    """What a plugin publishes.

    ``partial=False`` replaces the plugin's whole item set and fact set.
    ``partial=True`` merges: items by key, facts by key; keys in ``removed``
    are deleted from the item set.
    """

    items: tuple[Item, ...] = ()
    facts: Mapping[str, Any] = field(default_factory=dict)
    partial: bool = False
    removed: tuple[str, ...] = ()
    series: tuple[Series, ...] = ()  # plugin API 1.8; ``partial`` merges by name, else they replace the set

    def __post_init__(self) -> None:
        object.__setattr__(self, "series", tuple(self.series)[:MAX_SERIES])
        object.__setattr__(self, "items", tuple(self.items))
        object.__setattr__(self, "facts", _freeze(self.facts))
        object.__setattr__(self, "removed", tuple(self.removed))


class SourceState(str, enum.Enum):
    FRESH = "fresh"
    STALE = "stale"
    FAILED = "failed"
    AUTH_FAILED = "auth_failed"


@dataclass(frozen=True)
class SourceStatus:
    state: SourceState = SourceState.STALE
    last_ok: float | None = None
    last_error: str | None = None
    interval: float = 30.0
    since: float = 0.0  # when `state` last changed (epoch)


@dataclass(frozen=True)
class SourceView:
    """Read-only view of one source, handed to widgets."""

    source_id: str
    items: tuple[Item, ...]
    facts: Mapping[str, Any]
    status: SourceStatus
    now: float
    tz: str = "UTC"  # IANA name of the zone the displays use (general.timezone), for widgets that show times
    series: Mapping[str, Series] = _NO_SERIES  # the source's time series by name (plugin API 1.8)

    def item(self, key: str) -> Item | None:
        for it in self.items:
            if it.key == key:
                return it
        return None

    @property
    def problems(self) -> tuple[Item, ...]:
        return tuple(i for i in self.items if is_problem(i.severity))

    @property
    def worst(self) -> Severity:
        return worst(i.severity for i in self.items)

    @property
    def age(self) -> float | None:
        """Seconds since the last successful update (None if never)."""
        return None if self.status.last_ok is None else self.now - self.status.last_ok


@dataclass(frozen=True)
class Problem:
    key: str  # store-wide unique id, see module docstring
    source_id: str
    item_key: str
    title: str
    severity: Severity
    detail: str
    since: float
    acked: bool  # ttywall ack OR upstream_ack
    synthetic: bool = False  # True for the stale/failed/auth_failed source problem


@dataclass
class FlashPolicy:
    """Which severities flash. Modes: ``"until_ack"`` or ``"none"``."""

    modes: dict[Severity, str] = field(
        default_factory=lambda: {
            Severity.CRIT: "until_ack",
            Severity.WARN: "none",
            Severity.UNKNOWN: "none",
        }
    )
    flash_decay: float | None = None  # seconds; unacked flashing stops after this (all severities)
    calm: dict[Severity, float] = field(default_factory=dict)  # per severity: "calm to solid after N seconds"

    def mode(self, severity: Severity) -> str:
        return self.modes.get(severity, "none")

    def calm_after(self, severity: Severity) -> float | None:
        v = self.calm.get(severity)
        if v is None:
            return self.flash_decay
        return v if self.flash_decay is None else min(v, self.flash_decay)


@dataclass
class SourceAlertPolicy:
    """Per source override (17.6): ``never`` = never flash, else any flash setting that is given."""

    never: bool = False
    flash: FlashPolicy | None = None  # modes/calm given here replace the global ones for this source


@dataclass
class DisplayAlertPolicy:
    """Per display override (17.6)."""

    never_flash: bool = False
    screen_signal: str | None = None  # None = the global setting


@dataclass
class ProblemsPolicy:
    ack_ttl: float = 24 * 3600.0
    mute_default: float = 30 * 60.0
    mute_cap: float | None = 8 * 3600.0  # longest mute that can be set (17.6)
    mute_break: float | None = None  # a NEW crit breaks through a mute after this
    flash: FlashPolicy = field(default_factory=FlashPolicy)
    screen_signal: str = "border"  # whole-screen signal of a flashing crit: border | header | none
    flash_rate: float = 1.0  # Hz, 0.5 or 1 (never above 1)
    flashing: bool = True  # master switch (stored default; the MQTT switch and the web switch change it)
    sources: dict[str, SourceAlertPolicy] = field(default_factory=dict)
    displays: dict[str, DisplayAlertPolicy] = field(default_factory=dict)
    stale_factor: float = 3.0  # source is stale after stale_factor * interval
    startup_grace: float = 30.0  # no synthetic problem for a never-seen source this long
    backups: BackupPolicy = field(default_factory=BackupPolicy)  # late backup jobs (core/backups.py)


@dataclass
class _Ack:
    source_id: str
    severity: int
    at: float
    by: str = ""  # who, when it was not the web interface or MQTT ("keyboard at desk-1")


class Store:
    def __init__(
        self,
        *,
        path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.time,
        policy: ProblemsPolicy | None = None,
        runtime: Any = None,
    ) -> None:
        """``runtime``: object with ``runtime_read() -> dict | None`` and
        ``runtime_write(dict)`` (the settings store); else ``path``: a JSON
        file (tests, legacy); else nothing is persisted."""
        self.clock = clock
        self._runtime = runtime
        self._policy = policy or ProblemsPolicy()
        self.path = os.fspath(path) if path else None
        # Set by the app from config; read by render/layout.py.
        self.pages: Mapping[str, Any] = {}
        self.timezone: str = "UTC"  # general.timezone, set by the app
        self._widgets: dict[str, Mapping[str, Callable[..., Any]]] = {}
        self._items: dict[str, dict[str, Item]] = {}
        self._facts: dict[str, dict[str, Any]] = {}
        self._series: dict[str, dict[str, Series]] = {}
        self._series_ro: dict[str, Mapping[str, Series]] = {}
        self._facts_ro: dict[str, Mapping[str, Any]] = {}  # read-only views of _facts (the dicts are replaced, never mutated)
        self._status: dict[str, SourceStatus] = {}
        self._acks: dict[str, _Ack] = {}
        self._muted_until: float | None = None
        self._muted_at: float | None = None
        # since when no unacknowledged problem has been open (``clear_since``); not persisted on purpose
        self._clear_since: float | None = None
        self._flashing_enabled = self.policy.flashing
        self._display: dict[str, dict[str, Any]] = {}
        # when and by whom each display property was last set (17.5): {display: {prop: {"by", "at"}}}
        self._prov: dict[str, dict[str, dict[str, Any]]] = {}
        self.plugin_state: dict[str, Any] = {}  # source id -> what the instance keeps (plugin API 1.6 ``save_state``)
        self.display_missing: dict[str, float] = {}  # display id -> when it was first missing from the config (prune grace)
        self.webhook_state: dict[str, Any] = {}  # core/webhooks.py: pending `for:` returns, message/problem keys (#525)
        self.timers_state: dict[str, Any] = {}  # core/timers.py: what runs (end times), kept in the runtime state
        self.boards_state: dict[str, Any] = {}  # core/boards.py: values and undo steps, kept in the runtime state
        #: core/photos.py: source id -> slideshow -> hashes of the photos shown, so a restart does not begin again
        self.photos_state: dict[str, dict[str, str]] = {}
        self._photos_unsaved = False
        self._version = 0
        self._other_version = 0   # bumps that are not one source's data (#543)
        self._problems_version = 0   # bumps that can change the header counts (problems, OK items, freshness)
        self._src_version: dict[str, int] = {}
        self._problems_cache: tuple[tuple[int, int, int], list[Problem], dict[str, int]] | None = None
        # newest good backup per job (core/backups.py), rebuilt when items change; and the late-job state the last
        # tick saw, so a job that becomes late with time alone (no new snapshot) still wakes renders and MQTT
        self._backups_cache: dict[str, tuple[float | None, tuple[str, str]]] | None = None
        self._backups_seen: tuple[tuple[str, int], ...] = ()
        self._event = asyncio.Event()
        from ttywall.core.messages import MessageBoard

        # the message board (#130): kept in the runtime state; a change saves and wakes the render loop
        self.messages = MessageBoard(clock=clock, on_change=self._messages_changed)
        from ttywall.core.timeline import Timeline

        self.timeline = Timeline()  # incident history (#133), kept in the runtime state
        from ttywall.core.timeline import Annotations, object_timeline

        self.object_timeline = object_timeline()  # the same per object (item), only objects that had a problem
        self.annotations = Annotations()  # marks for acks, mutes and schedule boundaries on the timeline (#133)
        from ttywall.core.daylog import DayLog

        self.daylog = DayLog()  # what "The day as a picture" is painted from (#827), kept in the runtime state
        self._facts_up: dict[str, tuple[Any, int, Mapping[str, Any]]] = {}
        self._saved_at = self.clock()
        if self.path or self._runtime is not None:
            self._load()

    @property
    def policy(self) -> ProblemsPolicy:
        return self._policy

    @policy.setter
    def policy(self, value: ProblemsPolicy) -> None:
        self._policy = value
        self._problems_cache = None
        self._backups_cache = None

    def _messages_changed(self) -> None:
        self._dirty_save()
        self._bump()

    # ---- change notification -------------------------------------------------

    @property
    def version(self) -> int:
        return self._version

    def notify(self) -> None:
        """Wake everything waiting for a change (a keyboard became active or idle: MQTT, render loop)."""
        self._bump()

    def page_stamp(self, sources: Iterable[str] | None) -> tuple[int, ...]:
        """What a page's picture depends on (#543): the whole store version, or, for a page that shows only the named
        sources, the changes that are not one source's data, the problem counts and the versions of those sources."""
        if sources is None:
            return (self._version,)
        return (-1, self._other_version, self._problems_version, *(self._src_version.get(s, 0) for s in sorted(sources)))

    def _bump(self, source: str | None = None, problems: bool = True) -> None:
        """``source`` = only that source's data changed; ``problems`` = the problem counts may have changed too."""
        self._version += 1
        if source is None:
            self._other_version += 1
        else:
            self._src_version[source] = self._src_version.get(source, 0) + 1
            if problems:
                self._problems_version += 1
        ev, self._event = self._event, asyncio.Event()
        ev.set()

    async def wait_changed(self, since_version: int, timeout: float | None = None) -> int:
        """Return the current version once it differs from ``since_version``.

        Returns immediately when the store already moved on; on ``timeout``
        returns the (unchanged) current version.
        """
        if self._version == since_version:
            try:
                await asyncio.wait_for(self._event.wait(), timeout)
            except asyncio.TimeoutError:
                pass
        return self._version

    # ---- sources ---------------------------------------------------------------

    def register_source(
        self,
        source_id: str,
        interval: float = 30.0,
        widgets: Mapping[str, Callable[..., Any]] | None = None,
    ) -> None:
        """Declare a source (scheduler does this at start). Idempotent; for an
        existing source a new ``interval`` and ``widgets`` replace the old ones
        (config reload)."""
        if widgets is not None:
            self._widgets[source_id] = dict(widgets)
        st = self._status.get(source_id)
        if st is None:
            self._status[source_id] = SourceStatus(
                state=SourceState.STALE, interval=interval, since=self.clock()
            )
            self._items.setdefault(source_id, {})
            self._facts.setdefault(source_id, {})
            self._facts_ro.setdefault(source_id, MappingProxyType(self._facts[source_id]))
            self._bump()
        elif st.interval != interval:
            self._status[source_id] = replace(st, interval=interval)
            self._bump()

    def remove_source(self, source_id: str) -> bool:
        """Forget a source entirely: items, facts, status, widgets and acks of
        its problems (config reload removed or retyped the plugin)."""
        known = source_id in self._status or source_id in self._items
        self._items.pop(source_id, None)
        self._backups_cache = None
        self._facts.pop(source_id, None)
        self._facts_ro.pop(source_id, None)
        self._series.pop(source_id, None)
        self._series_ro.pop(source_id, None)
        self._status.pop(source_id, None)
        self._widgets.pop(source_id, None)
        self._facts_up.pop(source_id, None)
        self.timeline.forget(source_id)
        from ttywall.core.timeline import object_key, objects_of

        for k in objects_of(self.object_timeline, source_id):
            self.object_timeline.forget(object_key(source_id, k))
        if self.plugin_state.pop(source_id, None) is not None:
            self._dirty_save()
        if self.photos_state.pop(source_id, None) is not None:
            self._dirty_save()
        acks = [k for k, a in self._acks.items() if a.source_id == source_id]
        for k in acks:
            del self._acks[k]
        if acks:
            self._dirty_save()
        if known or acks:
            self._bump()
        return known

    def rename_source(self, old: str, new: str) -> None:
        """Everything kept under a source id moves to ``new`` (#230): items, facts, series, freshness, acks, incident
        history, the plugin's saved state. The mute is global and stays."""
        for table in (self._items, self._facts, self._facts_ro, self._series, self._series_ro, self._status,
                      self._widgets, self.plugin_state, self.photos_state, self._src_version):
            if old in table:
                table[new] = table.pop(old)
        self._facts_up.pop(old, None)
        self._backups_cache = None
        for key, ack in list(self._acks.items()):
            if ack.source_id == old:
                del self._acks[key]
                ack.source_id = new
                self._acks[new + key[len(old):]] = ack
        from ttywall.core.timeline import object_key, objects_of

        self.timeline.rename(old, new)
        for k in objects_of(self.object_timeline, old):
            self.object_timeline.rename(object_key(old, k), object_key(new, k))
        self.annotations.rename_source(old, new)
        self.daylog.rename(old, new)
        self._bump()
        self._dirty_save()

    def rename_display_value(self, prop: str, old: str, new: str) -> None:
        """A command's or schedule's override of ``prop`` (``dashboard``, ``theme``) that names ``old``."""
        for state in self._display.values():
            if state.get(prop) == old:
                state[prop] = new
        self._bump()
        self._dirty_save()

    def rename_saver_page(self, old: str, new: str) -> None:
        """A commanded or scheduled screensaver (and a commanded playlist) that shows page ``old`` (#905)."""
        was, now = f"page:{old}", f"page:{new}"
        for state in self._display.values():
            if isinstance(state.get("ss_playlist"), str):
                names = [x.strip() for x in state["ss_playlist"].split(",")]
                if was in names:
                    state["ss_playlist"] = ",".join(now if x == was else x for x in names)
        self.rename_display_value("screensaver", was, now)

    def rename_schedule(self, old: str, new: str) -> None:
        """Who set a display property: ``schedule <id>`` (``ended``)."""
        for prov in self._prov.values():
            for entry in prov.values():
                by = entry.get("by")
                if by in (f"schedule {old}", f"schedule {old} ended"):
                    entry["by"] = f"schedule {new}" + by[len(f"schedule {old}"):]
        self._bump()
        self._dirty_save()

    def fact(self, source_id: str, key: str, default: Any = None) -> Any:
        """One fact of a source without copying them all (cheap enough to call every second)."""
        return self._facts.get(source_id, {}).get(key, default)

    def source_health(self, source_id: str) -> tuple[str, float | None] | None:
        """(state value, seconds since the last successful update or None) of a source; None = unknown source."""
        st = self._status.get(source_id)
        if st is None:
            return None
        return st.state.value, (None if st.last_ok is None else max(0.0, self.clock() - st.last_ok))

    def widget_factories(self, source_id: str) -> Mapping[str, Callable[..., Any]]:
        return self._widgets.get(source_id, {})

    def source_ids(self) -> list[str]:
        return list(self._status)

    def publish(self, source_id: str, snapshot: Snapshot, *, refresh: bool = True) -> None:
        """Apply a snapshot. ``refresh=False`` changes items without counting as
        a successful update (used to promote rule ``for:`` holds from the
        scheduler; freshness must only come from the plugin)."""
        now = self.clock()
        if source_id not in self._status:
            self.register_source(source_id)
        old = self._items.get(source_id, {})
        old_sig = self._problem_sig(source_id)
        if snapshot.partial:
            new = dict(old)
            for k in snapshot.removed:
                new.pop(k, None)
            facts = dict(self._facts.get(source_id, {}))
            facts.update(snapshot.facts)
        else:
            new = {}
            facts = dict(snapshot.facts)
        for it in snapshot.items:
            prev = old.get(it.key)
            if prev is not None and prev.severity == it.severity:
                since = prev.since
                if (
                    (it.since is None or it.since == since)
                    and prev.title == it.title
                    and prev.detail == it.detail
                    and prev.upstream_ack == it.upstream_ack
                    and prev.labels == it.labels
                ):
                    new[it.key] = prev
                    continue
            else:
                since = it.since if it.since is not None else now
            new[it.key] = it if it.since == since else replace(it, since=since)
        if snapshot.partial:
            series = dict(self._series.get(source_id, {}))
        else:
            series = {}
        series.update({sr.name: sr for sr in snapshot.series})
        series = dict(list(series.items())[:MAX_SERIES])
        changed = new != old or facts != self._facts.get(source_id) or series != self._series.get(source_id, {})
        self._series[source_id] = series
        self._series_ro[source_id] = MappingProxyType(series)
        self._items[source_id] = new
        if new is not old:
            self._backups_cache = None
        self._facts[source_id] = facts
        self._facts_ro[source_id] = MappingProxyType(facts)
        st = self._status[source_id]
        was_state = st.state
        state_changed = False
        if refresh:
            self._status[source_id] = replace(
                st,
                state=SourceState.FRESH,
                last_ok=now,
                last_error=None,
                since=now if was_state is not SourceState.FRESH else st.since,
            )
            if was_state is not SourceState.FRESH:
                changed = True
                state_changed = True
        expired = self._expire(now)
        self._observe(source_id, now)
        if expired:
            self._bump()  # an expiry can touch any source: the whole store
        elif changed:
            self._bump(source_id, problems=(state_changed or self._problem_sig(source_id) != old_sig))

    def _problem_sig(self, source_id: str) -> tuple[frozenset, int]:
        """What one source adds to the header counts: its problem items and the number of its OK/info items."""
        items = self._items.get(source_id, {}).values()
        probs = frozenset((it.key, it.severity, it.upstream_ack) for it in items if is_problem(it.severity))
        return probs, sum(1 for it in items if it.severity <= Severity.INFO)

    def _level(self, sid: str, now: float) -> int:
        """The incident level of a source (core/timeline.py): crit, stale/unknown, warn or 0."""
        from ttywall.core import timeline as TL

        st = self._status.get(sid)
        level = 0
        newest = self._newest_backups()
        if st is not None and self._source_problem(sid, st, now) is not None:
            level = TL.STALE
        for it in self._items.get(sid, {}).values():
            sev = self._effective(sid, it, now, newest)[0]
            if sev >= Severity.CRIT:
                return TL.CRIT
            if sev is Severity.UNKNOWN:
                level = TL.STALE
            elif sev is Severity.WARN and not level:
                level = TL.WARN
        return level

    def _observe(self, sid: str, now: float) -> None:
        if sid not in self._status:
            return
        dirty = self.timeline.observe(sid, self._level(sid, now), now)
        if self._observe_objects(sid, now):
            dirty = True
        if dirty:
            self._dirty_save()

    def _observe_objects(self, sid: str, now: float) -> bool:
        """Per-object history: an object is tracked from its first problem on, then every level change is recorded."""
        from ttywall.core import timeline as TL

        ot = self.object_timeline
        first = self.timeline.first_seen(sid)
        newest = self._newest_backups()
        changed = False
        seen = set()
        for it in self._items.get(sid, {}).values():
            sev = self._effective(sid, it, now, newest)[0]
            lv = TL.CRIT if sev >= Severity.CRIT else TL.STALE if sev is Severity.UNKNOWN else TL.WARN if sev is Severity.WARN else 0
            k = TL.object_key(sid, it.key)
            if len(k) > TL.MAX_OBJECT_KEY:
                continue  # would not survive a save (load cuts keys): not tracked
            seen.add(k)
            if lv == 0 and not ot.has(k):
                continue
            if ot.observe(k, lv, now, first):
                changed = True
            if not lv and not ot.has_history(k):
                ot.forget(k)  # ok again and its closed history aged out
        for k in TL.objects_of(ot, sid):  # gone items: the problem ended
            ok = TL.object_key(sid, k)
            if ok in seen:
                continue
            if ot.observe(ok, 0, now):
                changed = True
            if not ot.has_history(ok):
                ot.forget(ok)  # gone and aged out: frees its place (at most MAX_OBJECTS are kept)
        return changed

    def set_source_status(
        self,
        source_id: str,
        state: SourceState,
        *,
        last_error: str | None = None,
        interval: float | None = None,
    ) -> None:
        """Record a source state change.

        ``FRESH`` also refreshes ``last_ok``: a watch/stream plugin with nothing
        new to publish calls ``ctx.set_status(FRESH)`` as a keepalive so the
        stale sweep does not fire. Other states leave ``last_ok`` alone."""
        now = self.clock()
        if source_id not in self._status:
            self.register_source(source_id, interval or 30.0)
        st = self._status[source_id]
        new = replace(
            st,
            state=state,
            last_ok=now if state is SourceState.FRESH else st.last_ok,
            last_error=last_error if state is not SourceState.FRESH else None,
            interval=interval if interval is not None else st.interval,
            since=now if state is not st.state else st.since,
        )
        if state is SourceState.FRESH and st.state is SourceState.FRESH and st.last_error == new.last_error \
                and st.interval == new.interval:
            self._status[source_id] = new  # keepalive only: no re-render needed
            return
        if new != st:
            self._status[source_id] = new
            self._observe(source_id, now)
            self._bump()

    def sweep_stale(self) -> None:
        """Mark FRESH sources STALE when older than stale_factor * interval."""
        now = self.clock()
        for sid, st in list(self._status.items()):
            if (
                st.state is SourceState.FRESH
                and st.last_ok is not None
                and now - st.last_ok > self.policy.stale_factor * st.interval
            ):
                self.set_source_status(sid, SourceState.STALE, last_error=st.last_error)

    def view(self, source_id: str) -> SourceView:
        st = self._status.get(source_id) or SourceStatus(since=self.clock())
        return SourceView(
            source_id=source_id,
            items=tuple(self._items.get(source_id, {}).values()),
            facts=self._facts_with_uptime(source_id),
            status=st,
            now=self.clock(),
            tz=self.timezone,
            series=self._series_ro.get(source_id) or _NO_SERIES,
        )

    def _facts_with_uptime(self, sid: str) -> Mapping[str, Any]:
        """The facts of a source plus ``uptime_24h/7d/30d`` (percent, core/timeline.py) once it has history; recomputed
        every 30 s at most. A fact the plugin publishes under the same name wins."""
        base = self._facts_ro.get(sid) or _NO_FACTS
        now = self.clock()
        up = self.timeline.facts(sid, now) if sid in self._status else {}
        if not up:
            return base
        bucket = int(now // 30)
        hit = self._facts_up.get(sid)
        if hit is not None and hit[0] is base and hit[1] == bucket:
            return hit[2]
        merged = MappingProxyType({**up, **base})
        self._facts_up[sid] = (base, bucket, merged)
        return merged

    # ---- problems ----------------------------------------------------------------

    @staticmethod
    def problem_key(source_id: str, item_key: str) -> str:
        return f"{source_id}|{item_key}"

    def _source_problem(self, sid: str, st: SourceStatus, now: float) -> Problem | None:
        """The synthetic ``unknown`` problem of a stale/failed source, if any."""
        if st.state is SourceState.FRESH:
            return None
        if (
            st.last_ok is None
            and st.last_error is None
            and now - st.since < self.policy.startup_grace
        ):
            return None
        label = {
            SourceState.STALE: "STALE",
            SourceState.FAILED: "FAILED",
            SourceState.AUTH_FAILED: "AUTH FAILED",
        }[st.state]
        ref = st.last_ok if st.last_ok is not None else st.since
        age = max(0, int(now - ref))
        detail = f"{label} {_fmt_age(age)}"
        if st.last_error:
            detail += f": {st.last_error}"
        key = self.problem_key(sid, SOURCE_ITEM_KEY)
        return Problem(
            key=key,
            source_id=sid,
            item_key=SOURCE_ITEM_KEY,
            title=sid,
            severity=Severity.UNKNOWN,
            detail=detail,
            since=st.since,
            acked=key in self._acks,
            synthetic=True,
        )

    def _newest_backups(self) -> dict[str, tuple[float | None, tuple[str, str]]]:
        """Newest good backup per job name over every source (a job reported by several sources is one job, owned by
        the item with the newest backup; when that item's source judged the age itself, no core problem is raised).
        Cached until the items or the policy change."""
        if not self._policy.backups.enabled:
            return {}
        if self._backups_cache is not None:
            return self._backups_cache
        out: dict[str, tuple[float | None, tuple[str, str]]] = {}
        for sid, items in self._items.items():
            for it in items.values():
                if BK.LABEL_JOB not in it.labels:
                    continue
                name = str(it.labels[BK.LABEL_JOB]).strip()
                if not name:
                    continue
                ts = BK.last_ok(it.labels)
                cur = out.get(name)
                if cur is None or (ts is not None and (cur[0] is None or ts > cur[0])):
                    out[name] = (ts, (sid, it.key))  # one owner per job: one problem, not one per source
        self._backups_cache = out
        return out

    def _backups_state(self, now: float) -> tuple[tuple[str, int], ...]:
        """Late-job severities of the jobs the core judges, to notice a job crossing a limit between snapshots."""
        out = []
        for name, (ts, (sid, key)) in self._newest_backups().items():
            it = self._items.get(sid, {}).get(key)
            if it is not None and BK.LABEL_JUDGED not in it.labels:
                out.append((name, int(BK.late_severity(name, ts, now, self._policy.backups)[0])))
        return tuple(sorted(out))

    def _effective(self, sid: str, it: Item, now: float, newest: dict[str, tuple[float | None, tuple[str, str]]] | None = None) -> tuple[Severity, float | None]:
        """Severity of an item for the problem list and the time it began (None: the item's own ``since``).
        A backup job item the source did not judge itself is late by the policy's age limits (core/backups.py),
        measured from the newest good backup of the job over all sources."""
        labels = it.labels
        if it.severity is not Severity.OK or BK.LABEL_JOB not in labels or BK.LABEL_JUDGED in labels \
                or not self._policy.backups.enabled:
            return it.severity, None
        name = str(labels[BK.LABEL_JOB]).strip()
        if not name:
            return it.severity, None
        if newest is None:
            newest = self._newest_backups()
        ts, owner = newest.get(name, (None, (sid, it.key)))
        if owner != (sid, it.key):
            return it.severity, None
        sev, _age, began = BK.late_severity(name, ts, now, self._policy.backups)
        return (sev, began or None) if sev is not Severity.OK else (it.severity, None)

    def _late_detail(self, it: Item, now: float, newest: dict[str, tuple[float | None, tuple[str, str]]]) -> str:
        name = str(it.labels[BK.LABEL_JOB]).strip()
        _sev, age, _began = BK.late_severity(name, newest[name][0], now, self._policy.backups)
        return "backup late: no good backup on record" if age is None else f"backup late: last good backup {_fmt_age(int(age))} ago"

    def _raw_problems(self) -> list[Problem]:
        """Open problems with ``acked`` set, unsorted, without expiring anything."""
        now = self.clock()
        acks = self._acks
        newest = self._newest_backups()
        out: list[Problem] = []
        for sid, items in self._items.items():
            for it in items.values():
                sev, began = self._effective(sid, it, now, newest)
                if is_problem(sev):
                    key = self.problem_key(sid, it.key)
                    out.append(
                        Problem(
                            key=key,
                            source_id=sid,
                            item_key=it.key,
                            title=it.title,
                            severity=sev,
                            detail=it.detail if sev is it.severity else self._late_detail(it, now, newest),
                            since=began if began is not None else it.since if it.since is not None else now,
                            acked=key in acks
                            or (sev >= Severity.WARN and bool(it.upstream_ack)),
                        )
                    )
        for sid, st in self._status.items():
            p = self._source_problem(sid, st, now)
            if p is not None:
                out.append(p)
        return out

    def _current_severity(self, source_id: str, item_key: str, now: float) -> Severity | None:
        """Severity of one open problem, or None when it is not open (no full scan)."""
        if item_key == SOURCE_ITEM_KEY:
            st = self._status.get(source_id)
            p = self._source_problem(source_id, st, now) if st is not None else None
            return p.severity if p is not None else None
        it = self._items.get(source_id, {}).get(item_key)
        if it is not None:
            sev = self._effective(source_id, it, now)[0]
            if is_problem(sev):
                return sev
        return None

    def _expire(self, now: float) -> bool:
        """Drop acks that resolved, were exceeded in severity or timed out."""
        if not self._acks and self._muted_until is None:
            return False
        changed = False
        for key, ack in list(self._acks.items()):
            drop = False
            if now - ack.at >= self.policy.ack_ttl:
                drop = True
            else:
                sev = self._current_severity(ack.source_id, key[len(ack.source_id) + 1 :], now)
                if sev is not None:
                    drop = int(sev) > ack.severity
                else:
                    # resolved, but only once the source has reported at least once
                    # (so acks loaded from disk survive until data arrives)
                    st = self._status.get(ack.source_id)
                    drop = st is not None and (st.last_ok is not None or st.last_error is not None)
            if drop:
                del self._acks[key]
                changed = True
        if self._muted_until is not None and now >= self._muted_until:
            self._muted_until = self._muted_at = None
            changed = True
        if changed:
            self._dirty_save()
        return changed

    def tick(self) -> bool:
        """Expire time-based state (acks, mute) and stale sources.

        Call about once a second. Bumps the version when something changed.
        """
        self.sweep_stale()
        now = self.clock()
        for sid in list(self._status):
            self._observe(sid, now)  # a source past its start-up grace without data is a problem too
        if (self.timeline.has_open() or self.object_timeline.has_open()) and now - self._saved_at > TL_HEARTBEAT:
            # an open incident's end after a crash is the last save (core/timeline.py load): keep it recent
            self._dirty_save()
        if self.daylog.tick(self, now):
            self._dirty_save()
        if self._photos_unsaved and now - self._saved_at >= self.PHOTO_SAVE_EVERY:
            self._dirty_save()
        changed = self._expire(now)
        seen = self._backups_state(now)
        if seen != self._backups_seen:
            self._backups_seen = seen
            changed = True
        if changed:
            self._bump()
        self.problems()  # notes when the last problem ended, also with no display attached (``clear_since``)
        return changed

    def problems(self) -> list[Problem]:
        """Open problems, worst first, unacked before acked, oldest first."""
        now = self.clock()
        if self._expire(now):
            self._bump()
        key = (self._version, int(now), id(self.policy))
        cached = self._problems_cache
        if cached is None or cached[0] != key:
            out = self._raw_problems()
            out.sort(key=lambda p: (p.acked, -int(p.severity), p.since, p.key))
            cached = self._problems_cache = (key, out, self._count(out))
            self._track_clear(out, now)
        return list(cached[1])

    def _track_clear(self, problems: list[Problem], now: float) -> None:
        if any(not p.acked for p in problems):
            self._clear_since = None
        elif self._clear_since is None and not any(  # a source that has not reported yet may still bring one
                st.state is not SourceState.FRESH and st.last_ok is None and st.last_error is None
                and now - st.since < self.policy.startup_grace for st in self._status.values()):
            self._clear_since = now

    @property
    def clear_since(self) -> float | None:
        """When the last unacknowledged problem ended (resolved or acknowledged); None while one is open, or while
        that is not known yet. After a restart it counts from when every source has reported: what happened while the
        server was down is not known."""
        self.problems()
        return self._clear_since

    @staticmethod
    def _count(ps: list[Problem]) -> dict[str, int]:
        c = {"crit": 0, "warn": 0, "unknown": 0}
        for p in ps:
            c[p.severity.label] += 1
        acked = sum(1 for p in ps if p.acked)
        return {**c, "acked": acked, "unacked": len(ps) - acked, "total": len(ps)}

    def counts(self) -> dict[str, int]:
        """Counters for headers/MQTT: crit, warn, unknown, acked, unacked, total."""
        self.problems()
        assert self._problems_cache is not None
        return dict(self._problems_cache[2])

    # ---- acknowledge ---------------------------------------------------------------

    def ack(self, key: str) -> bool:
        """Acknowledge one open problem by ``Problem.key``. False if not open."""
        for p in self.problems():
            if p.key == key:
                if not p.acked:
                    self._acks[key] = _Ack(p.source_id, int(p.severity), self.clock())
                    self.annotations.add(self.clock(), "ack", p.source_id, self.clock())
                    self._dirty_save()
                    self._bump()
                return True
        return False

    def ack_many(self, keys: Any, by: str | None = None) -> list[str]:
        """Acknowledge several open problems in one pass: one problem list, one save, one bump.

        Returns the keys that are open problems (newly acknowledged or already acknowledged); the rest are
        unknown. ``by`` names who acknowledged, for the ones newly acknowledged by ttywall."""
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return []
        open_ = {p.key: p for p in self.problems()}
        now = self.clock()
        found: list[str] = []
        changed = False
        for k in wanted:
            p = open_.get(k)
            if p is None:
                continue
            found.append(k)
            if not p.acked:
                a = _Ack(p.source_id, int(p.severity), now)
                if by is not None:
                    a.by = by[:80]
                self._acks[k] = a
                self.annotations.add(now, "ack", p.source_id, now)
                changed = True
        if changed:
            self._dirty_save()
            self._bump()
        return found

    def unack_many(self, keys: Any) -> list[str]:
        """Take back ttywall's acknowledgements; returns the keys that had one."""
        found = [k for k in dict.fromkeys(keys) if self._acks.pop(k, None) is not None]
        if found:
            self._dirty_save()
            self._bump()
        return found

    def set_ack_by(self, keys: Any, by: str) -> None:
        """Say who acknowledged (the keyboard of a display); only for acknowledgements of ttywall's own."""
        for k in keys:
            a = self._acks.get(k)
            if a is not None:
                a.by = by[:80]
        self._dirty_save()

    def annotate(self, ts: float, kind: str) -> None:
        """A mark on the timeline (a schedule boundary that was applied)."""
        if self.annotations.add(ts, kind, "", self.clock()):
            self._dirty_save()

    def ack_by(self, key: str) -> str:
        a = self._acks.get(key)
        return a.by if a else ""

    def ack_time(self, key: str) -> float | None:
        """When ttywall acknowledged this problem (None: not acknowledged by ttywall)."""
        a = self._acks.get(key)
        return a.at if a else None

    def ack_all(self) -> int:
        """Acknowledge every open problem; returns how many were newly acked.

        Problems already acknowledged (by ttywall or upstream, ``upstream_ack``)
        are skipped: when an upstream ack or downtime ends the problem must
        flash again instead of staying silenced by a ttywall ack."""
        n = 0
        now = self.clock()
        for p in self.problems():
            if not p.acked and p.key not in self._acks:
                self._acks[p.key] = _Ack(p.source_id, int(p.severity), now)
                self.annotations.add(now, "ack", p.source_id, now)
                n += 1
        if n:
            self._dirty_save()
            self._bump()
        return n

    # ---- mute / flashing ---------------------------------------------------------

    def mute(self, minutes: float | None = None) -> float:
        """Mute flashing for ``minutes`` (policy default when None). Returns until."""
        now = self.clock()
        minutes = self.policy.mute_default / 60 if minutes is None else minutes
        if self.policy.mute_cap is not None:
            minutes = min(minutes, self.policy.mute_cap / 60)
        self._muted_at = now
        self._muted_until = now + minutes * 60
        self.annotations.end_mute(now)  # a mute set again replaces the end of the one before
        self.annotations.add(now, "mute", "", now)
        self.annotations.add(self._muted_until, "unmute")
        self._dirty_save()
        self._bump()
        return self._muted_until

    def unmute(self) -> None:
        if self._muted_until is not None:
            self.annotations.end_mute(self.clock())
            self._muted_until = self._muted_at = None
            self._dirty_save()
            self._bump()

    @property
    def muted_until(self) -> float | None:
        if self._muted_until is not None and self.clock() >= self._muted_until:
            return None
        return self._muted_until

    @property
    def is_muted(self) -> bool:
        return self.muted_until is not None

    @property
    def flashing_enabled(self) -> bool:
        return self._flashing_enabled

    def set_flashing_enabled(self, on: bool) -> None:
        if on != self._flashing_enabled:
            self._flashing_enabled = on
            self._bump()

    def is_flashing(self, problem: Problem) -> bool:
        """Should this problem flash right now, per flash policy, ack and mute."""
        if not self._flashing_enabled or problem.acked:
            return False
        pol = self.policy.flash
        sp = self.policy.sources.get(problem.source_id)
        if sp is not None:
            if sp.never:
                return False
            if sp.flash is not None:
                pol = sp.flash
        if pol.mode(problem.severity) != "until_ack":
            return False
        now = self.clock()
        calm = pol.calm_after(problem.severity)
        if calm is not None and now - problem.since >= calm:
            return False
        if self.is_muted:
            mm = self.policy.mute_break
            breaks = (
                mm is not None
                and problem.severity is Severity.CRIT
                and self._muted_at is not None
                and problem.since > self._muted_at
                and now - problem.since >= mm
            )
            if not breaks:
                return False
        return True

    def flashing_problems(self) -> list[Problem]:
        return [p for p in self.problems() if self.is_flashing(p)]

    def needs_flash_clock(self) -> bool:
        return any(self.is_flashing(p) for p in self.problems())

    def screen_flash(self) -> bool:
        """True when the whole-screen signal should flash (a flashing crit)."""
        if self.policy.screen_signal == "none":
            return False
        return any(p.severity is Severity.CRIT for p in self.flashing_problems())

    def display_policy(self, display_id: str) -> DisplayAlertPolicy | None:
        return self.policy.displays.get(display_id)

    # ---- per display state ---------------------------------------------------------

    def set_display_state(
        self, display_id: str, *, page: str | None = None, screen: bool | None = None,
        dashboard: str | None = None, theme: str | None = None, rotate: bool | None = None,
        flash: bool | None = None, schedules: bool | None = None, mode: str | None = None,
        bell: str | None = None, lock_vt: bool | None = None, motion: bool | None = None,
        bell_quiet_from: str | None = None, bell_quiet_to: str | None = None, bell_quiet_mode: str | None = None,
        screensaver: str | None = None, ss_after: float | None = None, ss_resume_after: float | None = None,
        ss_blocked_acked: bool | None = None, ss_interrupt_on: str | None = None, ss_playlist: str | None = None,
        ss_every: float | None = None, ss_allow_heavy: bool | None = None, night: str | None = None, brightness: int | None = None,
        by: str | None = None, at: float | None = None,
    ) -> None:
        """Set the desired state of a display (kept across restarts and applied when it attaches). With ``by``
        the change is a COMMAND or a schedule boundary: it is remembered (who, when) for the precedence rule of
        17.5 and the Schedules page. Without it (the rotation timer, a display's own page change) it is not."""
        d = self._display.setdefault(display_id, {})
        before = dict(d)
        for name, value in (("page", page), ("screen", screen), ("dashboard", dashboard), ("theme", theme),
                            ("rotate", rotate), ("flash", flash), ("schedules", schedules), ("mode", mode),
                            ("bell", bell), ("lock_vt", lock_vt), ("motion", motion), ("bell_quiet_from", bell_quiet_from),
                            ("bell_quiet_to", bell_quiet_to), ("bell_quiet_mode", bell_quiet_mode),
                            ("screensaver", screensaver), ("ss_after", ss_after), ("ss_resume_after", ss_resume_after),
                            ("ss_blocked_acked", ss_blocked_acked), ("ss_interrupt_on", ss_interrupt_on),
                            ("ss_playlist", ss_playlist), ("ss_every", ss_every), ("ss_allow_heavy", ss_allow_heavy),
                            ("night", night), ("brightness", brightness)):
            if value is not None:
                d[name] = (value if isinstance(value, str) else float(value) if name in ("ss_after", "ss_resume_after", "ss_every")
                           else int(value) if name == "brightness" else bool(value))
                if by is not None and name != "schedules":
                    self._stamp(display_id, name, by, at)
        if d != before:
            self._dirty_save()
            self._bump()
        elif by is not None:
            self._dirty_save()

    def clear_display_state(self, display_id: str, *props: str, by: str | None = None, at: float | None = None) -> None:
        """Drop runtime overrides (the display goes back to its assignment for those properties)."""
        d = self._display.setdefault(display_id, {})
        changed = False
        for name in props:
            if name in d:
                del d[name]
                changed = True
            if by is not None:
                self._stamp(display_id, name, by, at)
        if changed:
            self._bump()
        if changed or by is not None:
            self._dirty_save()

    def _stamp(self, display_id: str, prop: str, by: str, at: float | None) -> None:
        self._prov.setdefault(display_id, {})[prop] = {"by": by, "at": float(self.clock() if at is None else at)}

    def stamp_display_prop(self, display_id: str, prop: str, by: str, at: float | None = None) -> None:
        self._stamp(display_id, prop, by, at)
        self._dirty_save()

    def set_plugin_state(self, sid: str, data: Any) -> None:
        """Keep (or with ``None`` drop) the state a source instance saved; limited to 64 KiB of JSON."""
        if data is None:
            if self.plugin_state.pop(sid, None) is not None:
                self._dirty_save()
            return
        try:
            size = len(json.dumps(data, sort_keys=True))
        except (TypeError, ValueError):
            log.warning("source %s: state is not JSON data, dropped", sid)
            return
        if size > 65536:
            log.warning("source %s: state of %d bytes is over the 64 KiB limit, dropped", sid, size)
            return
        self.plugin_state[sid] = json.loads(json.dumps(data))
        self._dirty_save()

    def get_plugin_state(self, sid: str) -> Any:
        v = self.plugin_state.get(sid)
        return json.loads(json.dumps(v)) if v is not None else None

    def save_timers(self, state: dict[str, Any]) -> None:
        """Persist the timer engine's state (end times, quick timers) with the rest of the runtime state."""
        self.timers_state = state
        self._dirty_save()

    def save_boards(self, state: dict[str, Any]) -> None:
        """Persist the board engine's values and undo steps with the rest of the runtime state."""
        self.boards_state = state
        self._dirty_save()

    PHOTO_SHOWS_MAX = 8        # slideshows remembered per source
    PHOTO_SAVE_EVERY = 300.0   # a photo changes every few seconds: not a write each time (SD cards)

    def photo_shown(self, source_id: str, show: str) -> str:
        return self.photos_state.get(source_id, {}).get(show, "")

    def set_photo_shown(self, source_id: str, show: str, shown: str) -> None:
        """Kept with the next save of the runtime state (at the latest five minutes from now, and at shutdown)."""
        shows = self.photos_state.setdefault(source_id, {})
        if shows.get(show) == shown:
            return
        shows.pop(show, None)
        shows[show] = shown
        while len(shows) > self.PHOTO_SHOWS_MAX:
            del shows[next(iter(shows))]
        self._photos_unsaved = True

    def save_webhooks(self, state: dict[str, Any]) -> None:
        """Persist what the webhook hub must not lose in a restart (pending ``for:`` returns, keyed messages and
        problems) with the rest of the runtime state."""
        self.webhook_state = state
        self._dirty_save()

    def forget_display(self, display_id: str) -> None:
        """Drop the runtime state and provenance of a deleted display (called by the delete API at once and by
        ``ViewerRegistry.prune_unknown_displays`` once a display has been missing from the config for PRUNE_GRACE)."""
        a = self._display.pop(display_id, None)
        b = self._prov.pop(display_id, None)
        if a is not None or b is not None:
            self._bump()
            self._dirty_save()

    RADAR_VIEWS_MAX = 32  # remembered radar views per display

    def radar_view(self, display_id: str, page: str) -> tuple[float | None, float, float, bool | None] | None:
        """The remembered radar view (range_km or None, de, dn, sweep or None) of a display's page, or None (#339)."""
        r = self._display.get(display_id, {}).get("radar")
        e = r.get(page) if isinstance(r, dict) else None
        return (e[0], e[1], e[2], e[3]) if isinstance(e, list) and len(e) == 4 else None

    def set_radar_view(self, display_id: str, page: str, view: tuple[float | None, float, float, bool | None] | None,
                       *, save: bool = True) -> None:
        """Remember (or, with ``None``, forget) the radar view of a display's page. Kept in the runtime state;
        ``save=False`` changes it in memory only (the caller saves later with ``flush_radar_views``)."""
        cur = self.radar_view(display_id, page)
        if cur == (tuple(view) if view is not None else None):
            return
        d = self._display.setdefault(display_id, {})
        r = d.setdefault("radar", {})
        if view is None:
            r.pop(page, None)
            if not r:
                d.pop("radar", None)
        else:
            r.pop(page, None)
            r[page] = list(view)
            while len(r) > self.RADAR_VIEWS_MAX:
                del r[next(iter(r))]
        if save:
            self._dirty_save()
        else:
            self._radar_unsaved = True

    def game_high(self, display_id: str, game: str) -> int:
        """The best score of a game on a display (#604)."""
        g = self._display.get(display_id, {}).get("games")
        v = g.get(game) if isinstance(g, dict) else 0
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0

    def set_game_high(self, display_id: str, game: str, score: int) -> None:
        """Remember a new best score (only a higher one is kept); kept in the runtime state."""
        if score <= self.game_high(display_id, game):
            return
        self._display.setdefault(display_id, {}).setdefault("games", {})[game] = int(score)
        self._dirty_save()

    def flush_radar_views(self) -> None:
        """Write view changes made with ``save=False``."""
        if getattr(self, "_radar_unsaved", False):
            self._radar_unsaved = False
            self._dirty_save()

    def reset_radar_views(self, display_id: str, page: str | None = None) -> list[str]:
        """Forget the remembered radar view of one page (or all pages) of a display; returns the pages that had one."""
        r = self._display.get(display_id, {}).get("radar")
        if not isinstance(r, dict):
            return []
        gone = [p for p in r if page is None or p == page]
        for p in gone:
            self.set_radar_view(display_id, p, None, save=False)
        if gone:
            self.flush_radar_views()
            self._bump()
        return gone

    def prune_radar_views(self, display_id: str, pages: Any) -> None:
        """Drop remembered radar views of pages that no longer exist."""
        r = self._display.get(display_id, {}).get("radar")
        if isinstance(r, dict):
            gone = [p for p in r if p not in pages]
            for p in gone:
                del r[p]
            if gone:
                if not r:
                    self._display[display_id].pop("radar", None)
                self._dirty_save()

    def set_display_missing(self, missing: dict[str, float]) -> None:
        """Persist when each display was first seen missing from the config (the prune grace survives a restart)."""
        if missing != self.display_missing:
            self.display_missing = dict(missing)
            self._dirty_save()

    def display_ids(self) -> set[str]:
        """Ids that have runtime state or provenance."""
        return set(self._display) | set(self._prov)

    def display_prov(self, display_id: str) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._prov.get(display_id, {}).items()}

    def display_state(self, display_id: str) -> dict[str, Any]:
        return dict(self._display.get(display_id, {}))

    # ---- persistence -----------------------------------------------------------------

    def _dirty_save(self) -> None:
        if self.path or self._runtime is not None:
            try:
                self.save()
            except Exception as e:  # noqa: BLE001 OSError or sqlite3.Error: never break the caller
                log.warning("cannot save state: %s", type(e).__name__)

    def save(self) -> None:
        """Atomically write acks, mute and display state (to the runtime
        backend, else to ``path``)."""
        if not self.path and self._runtime is None:
            return
        data = {
            "version": 1,
            "acks": {
                k: {"source": a.source_id, "severity": a.severity, "at": a.at, **({"by": a.by} if a.by else {})}
                for k, a in self._acks.items()
            },
            "mute": (
                {"until": self._muted_until, "at": self._muted_at}
                if self._muted_until is not None
                else None
            ),
            "displays": self._display,
            "provenance": self._prov,
            "messages": self.messages.to_doc(),
            "timeline": self.timeline.to_doc(self.clock()),
            "object_timeline": self.object_timeline.to_doc(self.clock()),
            "annotations": self.annotations.to_doc(),
            "daylog": self.daylog.to_doc(),
            "timers": self.timers_state,
            "boards": self.boards_state,
            "webhooks": self.webhook_state,
            "display_missing": self.display_missing,
            "plugins": self.plugin_state,
            "photos": self.photos_state,
        }
        self._photos_unsaved = False
        self._saved_at = self.clock()
        if self._runtime is not None:
            self._runtime.runtime_write(data)
            return
        tmp = f"{self.path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def _load(self) -> None:
        try:
            if self._runtime is not None:
                data = self._runtime.runtime_read()
                if data is None:
                    return
            else:
                assert self.path
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
            for k, a in data.get("acks", {}).items():
                self._acks[str(k)] = _Ack(str(a["source"]), int(a["severity"]), float(a["at"]), str(a.get("by", ""))[:80])
            m = data.get("mute")
            if m and float(m["until"]) > self.clock():
                self._muted_until = float(m["until"])
                self._muted_at = float(m.get("at", self.clock()))
            for did, d in data.get("displays", {}).items():
                self._display[str(did)] = {
                    k: v for k, v in d.items()
                    if k in ("page", "screen", "dashboard", "theme", "rotate", "flash", "schedules", "mode", "bell", "lock_vt", "motion",
                             "bell_quiet_from", "bell_quiet_to", "bell_quiet_mode", "screensaver",
                             "ss_after", "ss_resume_after", "ss_blocked_acked", "ss_interrupt_on", "ss_playlist",
                             "ss_every", "ss_allow_heavy", "night", "brightness")
                }
                gm = d.get("games")
                if isinstance(gm, dict):
                    okg = {str(k): v for k, v in gm.items()
                           if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 10**9}
                    if okg:
                        self._display[str(did)]["games"] = okg
                r = d.get("radar")
                if isinstance(r, dict):
                    ok = {}
                    for pg, e in list(r.items())[-self.RADAR_VIEWS_MAX:]:
                        try:
                            ent = [None if e[0] is None else float(e[0]), float(e[1]), float(e[2]),
                                   None if e[3] is None else bool(e[3])]
                        except (TypeError, ValueError, IndexError, KeyError):
                            continue
                        if all(x is None or math.isfinite(x) for x in ent[:3]) and (ent[0] is None or ent[0] > 0):
                            ok[str(pg)] = ent
                    if ok:
                        self._display[str(did)]["radar"] = ok
            self.messages.load(data.get("messages"))
            self.timeline.load(data.get("timeline"), self.clock())
            self.object_timeline.load(data.get("object_timeline"), self.clock())
            self.annotations.load(data.get("annotations"), self.clock())
            self.daylog.load(data.get("daylog"))
            if isinstance(data.get("display_missing"), dict):
                for k, v in data["display_missing"].items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):  # a bad entry only restarts its grace
                        self.display_missing[str(k)] = float(v)
            if isinstance(data.get("timers"), dict):
                self.timers_state = data["timers"]
            if isinstance(data.get("boards"), dict):
                self.boards_state = data["boards"]
            if isinstance(data.get("webhooks"), dict):
                self.webhook_state = data["webhooks"]
            if isinstance(data.get("plugins"), dict):
                self.plugin_state = {str(k): v for k, v in data["plugins"].items()}
            if isinstance(data.get("photos"), dict):
                self.photos_state = {str(k): {str(n): t for n, t in v.items() if isinstance(t, str)}
                                     for k, v in data["photos"].items() if isinstance(v, dict)}
            for did, props in (data.get("provenance") or {}).items():
                self._prov[str(did)] = {str(k): {"by": str(v["by"])[:80], "at": float(v["at"])}
                                        for k, v in props.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            # fail safe: a broken state file means everything flashes again
            log.warning("ignoring unreadable saved state (%s): %s", self.path or "database", e)
            self._acks.clear()
            self._muted_until = self._muted_at = None
            self._display.clear()
            self.display_missing.clear()
            self._prov.clear()


def _fmt_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} d"
