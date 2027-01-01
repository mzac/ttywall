"""Controller: the single command surface used by MQTT, the web interface and the API (and, through
``core.schedules``, by time schedules).

All methods are synchronous and non-blocking (they may schedule work).
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import Any, Iterator, Protocol, runtime_checkable

from ttywall.core.schedules import SCHEDULE_BY
from ttywall.core.state import Store

# Who is giving the command (17.5: the Schedules page shows "screen on: MQTT command at 23:31"). The caller of
# the controller sets it for the duration of the call; a schedule passes ``by=`` explicitly.
_SOURCE: contextvars.ContextVar[str] = contextvars.ContextVar("ttywall_command_source", default="command")


@contextlib.contextmanager
def command_source(label: str) -> Iterator[None]:
    token = _SOURCE.set(label[:80])
    try:
        yield
    finally:
        _SOURCE.reset(token)


@runtime_checkable
class Controller(Protocol):
    def set_screen(self, display: str, on: bool) -> None: ...
    def set_page(self, display: str, page: str) -> None: ...
    def next_page(self, display: str) -> None: ...
    def prev_page(self, display: str) -> None: ...
    def rotate(self, display: str, on: bool) -> None: ...
    def identify(self, display: str) -> None: ...
    def reset_radar_view(self, display: str, page: str | None = None) -> list[str]: ...
    def set_dashboard(self, display: str, dashboard: str | None) -> None: ...
    def set_theme(self, display: str, theme: str | None) -> None: ...
    def set_schedules(self, display: str, on: bool) -> None: ...
    def ack(self, key: str) -> bool: ...
    def ack_many(self, keys: Any, by: str | None = None) -> list[str]: ...
    def ack_all(self) -> None: ...
    def unack_many(self, keys: Any) -> list[str]: ...
    def mute(self, minutes: float) -> None: ...
    def unmute(self) -> None: ...
    def set_flashing(self, on: bool) -> None: ...


@runtime_checkable
class ViewerControl(Protocol):
    """What the Controller needs from transport/viewers.ViewerRegistry.

    Every method is a no-op returning False when the display has no live
    session; otherwise it applies the change and returns True. ``refresh(display)`` (optional) tells the
    registry that a dashboard, theme, flash or rotation override changed.
    """

    def command_screen(self, display: str, on: bool) -> bool: ...  # sends C {"screen": ...}
    def command_page(self, display: str, page: str) -> bool: ...
    def command_next_page(self, display: str) -> bool: ...
    def command_prev_page(self, display: str) -> bool: ...
    def command_rotate(self, display: str, on: bool) -> bool: ...
    def command_identify(self, display: str) -> bool: ...  # full-screen id for 5 s


class StoreController:
    """Concrete Controller over a Store and (optionally) a ViewerRegistry.

    Desired per-display state (page, screen, ...) is written to the Store so it
    survives restarts and is re-applied when a viewer attaches; ``viewers`` may
    be None (or a stub) in tests. Every command is stamped with who gave it and when (``by``, ``at``):
    schedules compare that stamp with their own boundaries (docs/architecture.md 17.5).
    """

    def __init__(self, store: Store, viewers: ViewerControl | None = None) -> None:
        self.store = store
        self.viewers = viewers
        self.audit: Any = None  # (actor, action, target) -> None, set by the app: audit of posts made without the web
        self.timers: Any = None  # core.timers.TimerEngine (the app sets it); None = no timers
        self.boards: Any = None  # core.boards.BoardEngine (the app sets it); None = no boards

    # ---- message board (#130, core/messages.py) -------------------------------------------------------------------

    def post_message(self, text: Any, *, by: str | None = None, origin: str = "mqtt", config: Any = None,
                     audit: bool = True, **fields: Any) -> Any:
        """Post a message (``title``, ``severity``, ``ttl`` | ``until``, ``target``, ``flash``); raises
        ``MessageRefused``. The web and the API audit themselves (``audit=False``)."""
        who = self._by(by)
        m = self.store.messages.post(text, by=who, origin=origin, config=config, **fields)
        if audit and self.audit is not None:
            self.audit(who, "message_post", f"{m.id} {m.severity} -> {m.target}")
        return m

    def delete_message(self, mid: str, *, by: str | None = None, audit: bool = True) -> bool:
        m = self.store.messages.delete(mid)
        if m is not None and audit and self.audit is not None:
            self.audit(self._by(by), "message_delete", mid)
        return m is not None

    def clear_messages(self, *, by: str | None = None, audit: bool = True) -> int:
        n = self.store.messages.clear()
        if n and audit and self.audit is not None:
            self.audit(self._by(by), "message_clear", f"{n} message(s)")
        return n

    # ---- timers (#105): the same surface for MQTT, the web interface and the API ---------------------------------

    def timer_command(self, key: str, action: str, value: Any = None, *, by: str | None = None) -> dict[str, Any]:
        """``start`` / ``pause`` / ``resume`` / ``cancel`` / ``add`` / ``label`` on one timer (``<source>/<id>``). Raises
        ``core.timers.TimerError``. Commands are applied in the order they arrive: the latest wins."""
        from ttywall.core.timers import TimerError

        if self.timers is None:
            raise TimerError("unknown_timer", "timers are not available")
        return self.timers.command(key, action, value, by=self._by(by))

    def quick_timer(self, label: str, seconds: Any, *, source: str | None = None, by: str | None = None) -> dict[str, Any]:
        from ttywall.core.timers import TimerError

        if self.timers is None:
            raise TimerError("unknown_timer", "timers are not available")
        return self.timers.quick(label, seconds, source=source, by=self._by(by))

    # ---- boards (#812, core/boards.py): keys, MQTT, the web interface and the API -------------------------------

    def _board_engine(self) -> Any:
        from ttywall.core.boards import BoardError

        if self.boards is None:
            raise BoardError("unknown_board", "boards are not available", 404)
        return self.boards

    def board_command(self, key: str, action: str, field: str | None = None, value: Any = None, *,
                      by: str | None = None, origin: str = "mqtt", audit: bool = True) -> dict[str, Any]:
        """One change of a board (``<source>/<id>``). Raises ``core.boards.BoardError``."""
        who = self._by(by)
        out = self._board_engine().command(key, action, field, value, by=who, origin=origin)
        if out["changed"] and audit and self.audit is not None:
            self.audit(who, f"board_{action}", self.board_audit_text(out, origin))
        return out

    def board_import(self, key: str, field: str, text: Any, *, mode: str = "replace", dry_run: bool = True,
                     by: str | None = None, origin: str = "api", audit: bool = True) -> dict[str, Any]:
        who = self._by(by)
        out = self._board_engine().import_rows(key, field, text, mode=mode, dry_run=dry_run, by=who, origin=origin)
        if out["changed"] and audit and self.audit is not None:
            self.audit(who, "board_import", f"{out['key']} {out['field']} {mode} {out['read']} row(s) ({origin})")
        return out

    def board_audit_text(self, out: dict[str, Any], origin: str) -> str:
        """What the audit log says about a change. Free text (text fields, list cells) is never in it; numbers and
        choices (which come from the configuration) are."""
        text = f"{out['key']} {out['field'] or ''}".strip()
        value = out.get("value")
        if out.get("field") and out["action"] != "undo" and not isinstance(value, list) and value is not None:
            f = self._board_engine().get(out["key"]).field_def(out["field"])
            if f.type in ("number", "choice"):
                text += f" = {value}"
        elif out["action"] in ("order", "call", "collect") and value:
            text += f" {value}"  # an order number (#818), never a name
        return f"{text} ({origin})"

    @staticmethod
    def _by(by: str | None) -> str:
        return by if by is not None else _SOURCE.get()

    def set_screen(self, display: str, on: bool, *, by: str | None = None, at: float | None = None) -> None:
        self.store.set_display_state(display, screen=on, by=self._by(by), at=at)
        if self.viewers:
            self.viewers.command_screen(display, on)

    def set_page(self, display: str, page: str, *, by: str | None = None, at: float | None = None) -> None:
        self.store.set_display_state(display, page=page, by=self._by(by), at=at)
        if self.viewers:
            self.viewers.command_page(display, page)

    # ---- video walls (#134): one command for every member of a wall ------------------------------------------------

    def wall_command(self, wall: Any, name: str, value: Any = None, *, by: str | None = None,
                     at: float | None = None) -> None:
        """``screen`` (on/off), ``page``, ``next_page``, ``prev_page``, ``rotate`` (on/off) or ``identify`` for every member of ``wall``
        (a ``core.walls.Wall``). The members share the page of the lead, so the page is set on all of them (the lead
        may be away; whichever drives the wall then has it). A wall with a fixed ``page`` ignores page and rotate commands:
        raises ``ValueError`` for those."""
        if name in ("page", "next_page", "prev_page", "rotate") and wall.page:
            raise ValueError(f"wall {wall.id} shows the fixed page {wall.page!r}: change it in the wall's settings")
        members = wall.members()
        if name == "screen":
            for d in members:
                self.set_screen(d, bool(value), by=by, at=at)
        elif name == "page":
            for d in members:
                self.set_page(d, str(value), by=by, at=at)
        elif name in ("next_page", "prev_page"):
            driver = next((d for d in members if self.viewers is not None
                           and getattr(self.viewers, "get", lambda _d: None)(d) is not None), members[0])
            step = (self.next_page if name == "next_page" else self.prev_page)
            step(driver)
            v = getattr(self.viewers, "get", lambda _d: None)(driver) if self.viewers else None
            page = getattr(v, "page", None)
            if page:  # the others follow the one that moved (and a restart keeps it)
                for d in members:
                    if d != driver:
                        self.set_page(d, page, by=by, at=at)
        elif name == "rotate":
            for d in members:
                self.rotate(d, bool(value), by=by, at=at)
        elif name == "identify":
            for d in members:
                self.identify(d)
        else:
            raise ValueError(f"unknown wall command {name!r}")

    def next_page(self, display: str) -> None:
        if self.viewers:
            self.viewers.command_next_page(display)

    def prev_page(self, display: str) -> None:
        if self.viewers:
            self.viewers.command_prev_page(display)

    def rotate(self, display: str, on: bool, *, by: str | None = None, at: float | None = None) -> None:
        self.store.set_display_state(display, rotate=on, by=self._by(by), at=at)
        if self.viewers:
            self.viewers.command_rotate(display, on)

    def update_client(self, display: str, *, by: str | None = None, audit: bool = True) -> str:
        """#279: "a new client is available" to one display, a hint it may refuse. Returns what happened
        (``ViewerRegistry.command_update_client``). The web API audits itself (``audit=False``)."""
        fn = getattr(self.viewers, "command_update_client", None)
        result = fn(display) if fn is not None else "not_connected"
        if audit and self.audit is not None:
            self.audit(self._by(by), "client_update", f"{display}: {result}")
        return result

    def console_rotate(self, display: str, turns: int, *, by: str | None = None, audit: bool = True) -> str:
        """Turn a display's console (0-3 quarter turns clockwise). Returns what happened
        (``ViewerRegistry.command_console_rotate``). The web API audits itself (``audit=False``)."""
        fn = getattr(self.viewers, "command_console_rotate", None)
        result = fn(display, turns) if fn is not None else "not_connected"
        if audit and self.audit is not None:
            self.audit(self._by(by), "console_rotate", f"{display}: {turns * 90} {result}")
        return result

    def identify(self, display: str) -> None:
        if self.viewers:
            self.viewers.command_identify(display)

    def set_camera(self, display: str, camera: str, seconds: float | None = None, *, by: str | None = None,
                   at: float | None = None) -> str:
        """Show a camera full screen on a graphics display (a name as shown or ``<source>/<camera>``) for ``seconds``
        (None = 2 min, 0 = until cleared). Raises ``CameraRefused`` (``not_connected``, ``not_graphics``,
        ``no_truecolour``, ``unknown_camera``, ...). Memory only; the latest command wins (a page command ends it)."""
        from ttywall.core.camctl import CameraRefused

        fn = getattr(self.viewers, "command_camera", None)
        if fn is None:
            raise CameraRefused("not_connected", "the display is not connected")
        return fn(display, camera, seconds, by=self._by(by), at=at)

    def clear_camera(self, display: str, *, by: str | None = None) -> None:
        fn = getattr(self.viewers, "clear_camera", None)
        if fn is not None:
            fn(display, by=self._by(by))

    def reset_radar_view(self, display: str, page: str | None = None, *, by: str | None = None) -> list[str]:
        """Forget the remembered radar zoom, pan and sweep of a display (one page, or all) (#365)."""
        fn = getattr(self.viewers, "reset_radar_view", None)
        if fn is not None:
            return fn(display, page, by=self._by(by))
        return self.store.reset_radar_views(display, page)

    # ---- M11: what a display shows now (an override of its assignment; None goes back to the assignment) -----

    def _refresh(self, display: str) -> None:
        refresh = getattr(self.viewers, "refresh", None)
        if refresh:
            refresh(display)

    def _override(self, display: str, prop: str, value: Any, by: str | None, at: float | None) -> None:
        if value is None:
            self.store.clear_display_state(display, prop, by=self._by(by), at=at)
        else:
            self.store.set_display_state(display, **{prop: value}, by=self._by(by), at=at)
        self._refresh(display)

    def set_dashboard(self, display: str, dashboard: str | None, *, by: str | None = None,
                      at: float | None = None) -> None:
        self._override(display, "dashboard", dashboard, by, at)

    def set_theme(self, display: str, theme: str | None, *, by: str | None = None, at: float | None = None) -> None:
        self._override(display, "theme", theme, by, at)

    def set_mode(self, display: str, mode: str | None, *, by: str | None = None, at: float | None = None) -> None:
        """D26: ``text`` or ``graphics`` for this display now; None goes back to its setting."""
        self._override(display, "mode", mode, by, at)

    def set_night(self, display: str, night: str | None, *, by: str | None = None, at: float | None = None) -> None:
        """#799: ``off`` or ``red`` for this display now; None goes back to its setting."""
        self._override(display, "night", night, by, at)

    def set_brightness(self, display: str, brightness: int | None, *, by: str | None = None,
                       at: float | None = None) -> None:
        """#799: 10-100 percent for this display now; None goes back to its setting."""
        self._override(display, "brightness", brightness, by, at)

    def set_bell(self, display: str, bell: str | None, *, by: str | None = None, at: float | None = None) -> None:
        """#135: ``off``, ``once`` or ``repeat`` for this display now; None goes back to its setting."""
        self._override(display, "bell", bell, by, at)

    def set_bell_quiet(self, display: str, part: str, value: str | None, *, by: str | None = None,
                       at: float | None = None) -> None:
        """#442: ``part`` is ``from`` or ``to`` ("HH:MM") or ``mode`` (``off`` | ``once``) of the quiet hours for this
        display now; None goes back to its setting. To switch quiet hours off now, set from and to to the same time."""
        self._override(display, f"bell_quiet_{part}", value, by, at)

    def clear_bell_quiet(self, display: str, *, by: str | None = None, at: float | None = None) -> None:
        """#464: drop every quiet-hours override (from, to, mode) of this display: back to its setting."""
        for part in ("from", "to", "mode"):
            self.set_bell_quiet(display, part, None, by=by, at=at)

    def set_vt_lock(self, display: str, on: bool | None, *, by: str | None = None, at: float | None = None) -> None:
        """#272: refuse console switching on this display now; None goes back to its setting."""
        self._override(display, "lock_vt", on, by, at)

    def set_motion(self, display: str, on: bool | None, *, by: str | None = None, at: float | None = None) -> None:
        """#562: let pixel boxes animate on this display now; None goes back to its setting."""
        self._override(display, "motion", on, by, at)

    def set_screensaver(self, display: str, style: str | None, *, by: str | None = None,
                        at: float | None = None) -> None:
        """#89: ``off``, a saver name or ``random`` for this display now (it shows after a short quiet time);
        None goes back to its setting."""
        self._override(display, "screensaver", style, by, at)

    def end_screensaver(self, display: str, *, by: str | None = None) -> bool:
        """#902: a key ended the saver on a display. One that a command started is taken back (the display's own
        setting applies again, as with ``set_screensaver(display, None)``); a schedule's keeps its period and an
        ``off`` stays. Unlike that call, rotation and the page are left as they are. True when one was taken back."""
        if self.store.display_state(display).get("screensaver") in (None, "off"):
            return False
        if self.store.display_prov(display).get("screensaver", {}).get("by", "").startswith(SCHEDULE_BY):
            return False
        self.store.clear_display_state(display, "screensaver", by=self._by(by))
        return True

    def set_screensaver_option(self, display: str, name: str, value: float | bool | str | None, *, by: str | None = None,
                               at: float | None = None) -> None:
        """#556: ``after`` / ``resume_after`` / ``every`` (minutes), ``blocked_acked``, ``allow_heavy``,
        ``interrupt_on`` (a ``screensaver.INTERRUPT_CHOICES`` label) or ``playlist`` (``a,b`` or ``all``) for this
        display now; None goes back to its setting."""
        prop = {n: f"ss_{n}" for n in ("after", "resume_after", "blocked_acked", "every", "allow_heavy",
                                       "interrupt_on", "playlist")}[name]
        self._override(display, prop, value, by, at)

    def set_flash(self, display: str, on: bool | None, *, by: str | None = None, at: float | None = None) -> None:
        self._override(display, "flash", on, by, at)

    def set_rotate_override(self, display: str, on: bool | None, *, by: str | None = None,
                            at: float | None = None) -> None:
        """A schedule's rotate: None = as assigned (the dashboard's ``every`` decides)."""
        if on is None:
            self.store.clear_display_state(display, "rotate", by=self._by(by), at=at)
            self._refresh(display)
        else:
            self.rotate(display, on, by=by, at=at)

    def set_schedules(self, display: str, on: bool) -> None:
        self.store.set_display_state(display, schedules=on)

    def ack(self, key: str) -> bool:
        return self.store.ack(key)

    def ack_many(self, keys: Any, by: str | None = None) -> list[str]:
        return self.store.ack_many(keys, by)

    def ack_all(self) -> None:
        self.store.ack_all()

    def unack_many(self, keys: Any) -> list[str]:
        return self.store.unack_many(keys)

    def mute(self, minutes: float) -> None:
        self.store.mute(minutes)

    def unmute(self) -> None:
        self.store.unmute()

    def set_flashing(self, on: bool) -> None:
        self.store.set_flashing_enabled(on)
