"""MQTT bridge: Home Assistant discovery, state publishing, commands.

Pure functions (``discovery_messages``, ``state_messages``, ``parse_command``)
build topics and payloads so tests need no broker; ``MqttBridge`` wires them to
aiomqtt with a reconnect loop. See docs/architecture.md 5.1 and 5.2.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import secrets
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiomqtt

from ttywall import __version__
from ttywall.config import Config, ConfigError, get_secret, get_value
from ttywall.control.controller import Controller, StoreController, command_source
from ttywall.control.metrics import Metrics
from ttywall.core.clientver import update_text
from ttywall.core.schedules import fmt_hhmm, parse_hhmm
from ttywall.core.screensaver import INTERRUPT_CHOICES as SS_INTERRUPTS, interrupt_label as ss_interrupt_label, \
    page_of as ss_page_of, parse_playlist as ss_parse_playlist, playlist_text as ss_playlist_text
from ttywall.core.screensaver import styles as ss_styles, effective as ss_effective, settings as ss_settings
from ttywall.core.dashboards import effective_bell, effective_look, effective_motion, effective_vt_lock, effective_dashboard, effective_mode, effective_theme_name, schedules_enabled
from ttywall.core.severity import Severity
from ttywall.core.walls import wall_of
from ttywall.core.state import SourceState, Store

log = logging.getLogger("ttywall.mqtt")

PROJECT_URL = "https://github.com/mzac/ttywall"
DEBOUNCE = 0.5
POLL = 1.0
BACKOFF_MIN, BACKOFF_MAX = 1.0, 60.0
MUTE_MIN, MUTE_MAX = 5, 480
ROTATIONS = ["0", "90", "180", "270"]  # degrees clockwise; the index is the wire value
ROTATION_UNSUPPORTED = "not supported by this device"
OFFLINE_TIMEOUT = 3.0  # seconds allowed for the shutdown 'offline' publishes

Message = tuple[str, str, bool]  # topic, payload, retain (QoS decided by caller)


def ident(s: str) -> str:
    """Make ``s`` safe for MQTT discovery node/object ids and unique_ids."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", s)


@dataclass(frozen=True)
class Names:
    instance: str
    prefix: str

    @classmethod
    def of(cls, config: Config) -> Names:
        m = config.mqtt or {}
        return cls(str(m.get("instance", "ttywall")), str(m.get("discovery_prefix", "homeassistant")))

    @property
    def server_device(self) -> str:
        return ident(self.instance)

    def display_device(self, display: str) -> str:
        return f"{self.server_device}_{ident(display)}"

    @property
    def availability(self) -> str:
        return f"{self.instance}/availability"

    @property
    def state(self) -> str:
        return f"{self.instance}/state"

    def entity_state(self, entity: str) -> str:
        return f"{self.instance}/{entity}/state"

    def entity_set(self, entity: str) -> str:
        return f"{self.instance}/{entity}/set"

    def d_availability(self, d: str) -> str:
        return f"{self.instance}/display/{d}/availability"

    def d_state(self, d: str) -> str:
        return f"{self.instance}/display/{d}/state"

    def d_entity_state(self, d: str, entity: str) -> str:
        return f"{self.instance}/display/{d}/{entity}/state"

    def d_entity_set(self, d: str, entity: str) -> str:
        return f"{self.instance}/display/{d}/{entity}/set"

    # video walls (#134): one device per enabled wall, topics under <instance>/wall/<id>/
    def wall_device(self, wall: str) -> str:
        return f"{self.server_device}_wall_{ident(wall)}"

    def w_state(self, wall: str) -> str:
        return f"{self.instance}/wall/{wall}/state"

    def w_entity_state(self, wall: str, entity: str) -> str:
        return f"{self.instance}/wall/{wall}/{entity}/state"

    def w_entity_set(self, wall: str, entity: str) -> str:
        return f"{self.instance}/wall/{wall}/{entity}/set"

    # timers (#105): one device per configured timer, topics under <instance>/timer/<source>/<id>/
    def timer_device(self, src: str, tid: str) -> str:
        return f"{self.server_device}_timer_{ident(src)}_{ident(tid)}"

    def t_state(self, src: str, tid: str) -> str:
        return f"{self.instance}/timer/{src}/{tid}/state"

    def t_event(self, src: str, tid: str) -> str:
        return f"{self.instance}/timer/{src}/{tid}/event"

    def t_entity_state(self, src: str, tid: str, entity: str) -> str:
        return f"{self.instance}/timer/{src}/{tid}/{entity}/state"

    def t_entity_set(self, src: str, tid: str, entity: str) -> str:
        return f"{self.instance}/timer/{src}/{tid}/{entity}/set"

    # boards (#812): one device per board, topics under <instance>/board/<source>/<id>/
    def board_device(self, src: str, bid: str) -> str:
        return f"{self.server_device}_board_{ident(src)}_{ident(bid)}"

    def b_state(self, src: str, bid: str) -> str:
        return f"{self.instance}/board/{src}/{bid}/state"

    def b_entity_set(self, src: str, bid: str, entity: str) -> str:
        return f"{self.instance}/board/{src}/{bid}/{entity}/set"

    @property
    def timer_events(self) -> str:
        """Every finished timer (quick ones too) as JSON, not retained: for automations."""
        return f"{self.instance}/timer_event"

    @property
    def ha_status(self) -> str:
        return f"{self.prefix}/status"

    def config_topic(self, component: str, device: str, obj: str) -> str:
        return f"{self.prefix}/{component}/{device}/{device}_{obj}/config"


# ---- discovery -------------------------------------------------------------------


def _origin() -> dict[str, str]:
    return {"name": "ttywall", "sw_version": __version__, "support_url": PROJECT_URL}


def page_options(config: Config, display: str) -> list[str]:
    """Options of the Page select: the pages of the display's dashboard, and of every dashboard when a command
    or schedule can switch it (the option list must not change while the display's dashboard does)."""
    out = config.page_names_for(display)
    if config.dashboards:
        for d in config.dashboards.values():
            out += [p for p in d.pages if p not in out]
    wall = wall_of(config.walls, display)
    if wall is not None and wall.page and wall.page not in out:
        out.append(wall.page)  # what the display shows must be one of the options
    return out


def wall_page_options(config: Config, wall: Any) -> list[str]:
    """Options of a wall's Page select: the pages the lead can show (a fixed ``page`` is the only one)."""
    if wall.page:
        return [wall.page]
    return page_options(config, wall.lead)


def camera_options(config: Config, store: Store | None, displays: list[str] | None = None) -> dict[str, list[str]]:
    """The options of every display's Camera select: ``none`` first, then camera names (core/camctl.py)."""
    from ttywall.core import camctl

    out: dict[str, list[str]] = {}
    for d in displays if displays is not None else list(config.displays):
        try:
            out[d] = camctl.options(config, store, d) if store is not None else [camctl.NONE]
        except Exception:  # noqa: BLE001 a broken page config must not stop the discovery
            out[d] = [camctl.NONE]
    return out


def timer_defs(config: Config) -> list[Any]:
    """The configured (not quick) timers of every ``timer`` source: what gets entities."""
    from ttywall.core import timers as T

    out: list[Any] = []
    for p in config.plugins:
        if p.type == "timer":
            out += T.parse_defs(p.id, p.raw, config.timezone or "UTC")
    return out


def has_timer_source(config: Config) -> bool:
    """A ``timer`` source exists, so quick timers can be started (they need one even with no timers defined)."""
    return any(p.type == "timer" for p in config.plugins)


def timer_minutes_default(d: Any) -> float:
    return float(min(1440, max(1, round(d.duration / 60)))) if getattr(d, "duration", 0) else 5.0


def board_defs(config: Config) -> list[Any]:
    """The boards of every ``board`` source: what gets entities (#812)."""
    from ttywall.core import boards as B
    from ttywall.core import schoolday as S

    from ttywall.core import household as H

    out = [d for p in config.plugins if p.type == "board" for d in B.parse_defs(p.id, p.raw)]
    for p in config.plugins:  # today's override of a school day (#822), with the plans of the pasted rows
        if p.type == S.KIND and (d := S.current_def(p.id, p.raw, B.engine())) is not None:
            out.append(d)
    for p in config.plugins:  # a household's privacy, dinner list and turns (#825)
        if p.type == H.KIND:
            from ttywall.plugins.household import board_def

            out.append(board_def(p.id, p.raw))
    for p in config.plugins:  # the "done" marks and the pasted list of due dates (#993)
        if p.type == "due_dates":
            from ttywall.plugins.due_dates import board_def as due_def

            out.append(due_def(p.id, p.raw))
    return out


def school_plans(config: Config) -> list[Any]:
    """The plans each school day offers: they change without a configuration change when a timetable is pasted."""
    if not any(p.type == "schoolday" for p in config.plugins):
        return []
    return [(d.key, d.field_def("plan").choices) for d in board_defs(config) if d.kind == "schoolday"]


BOARD_NUMBER_LIMIT = 1_000_000_000  # Home Assistant's number needs bounds; a field's own min/max wins
BOARD_ATTR_ROWS = 50  # rows of a list in the sensor's attributes


def _board_entities(n: Names, d: Any, sdev: str, sa: list[dict[str, str]], add: Any) -> None:
    dev = n.board_device(d.source, d.id)
    block = {"identifiers": [dev], "name": f"{n.instance} board {d.label}", "manufacturer": "ttywall",
             "model": "ttywall board", "via_device": sdev}
    st = n.b_state(d.source, d.id)

    def ent(component: str, obj: str, name: str, **kw: Any) -> None:
        add(component, dev, block, obj, name, sa, **kw)

    def button(obj: str, topic: str, name: str, icon: str) -> None:
        ent("button", obj, name, command_topic=n.b_entity_set(d.source, d.id, topic), payload_press="PRESS", icon=icon)

    if d.home is not None:  # #825: a button per task
        for i, t in enumerate(d.home.turns, 1):
            for action, word, icon in (("done", "Done", "mdi:check"), ("swap", "Swap", "mdi:swap-horizontal")):
                # the task's number, not its name: a name in a task name must not be announced
                ent("button", f"{action}_{i}", f"{word}: turn {i}", command_topic=n.b_entity_set(d.source, d.id, action),
                    payload_press=str(i), icon=icon)
    if d.due is not None:  # #993: the name of the row that is done
        ent("text", "done", "Mark done", command_topic=n.b_entity_set(d.source, d.id, "done"), min=0, max=60,
            icon="mdi:check")
    for f in d.fields:
        cmd = n.b_entity_set(d.source, d.id, f.id)
        tpl = f"{{{{ value_json['{f.id}'] }}}}"
        if f.type == "number":
            ent("number", f"f_{f.id}", f.label, command_topic=cmd, state_topic=st, value_template=tpl,
                min=f.minimum if f.minimum is not None else -BOARD_NUMBER_LIMIT,
                max=f.maximum if f.maximum is not None else BOARD_NUMBER_LIMIT, step=max(0.001, f.step), mode="box",
                icon="mdi:counter")
            button(f"up_{f.id}", f"{f.id}.up", f"{f.label} +", "mdi:plus")
            button(f"down_{f.id}", f"{f.id}.down", f"{f.label} -", "mdi:minus")
        elif f.type == "text":
            ent("text", f"f_{f.id}", f.label, command_topic=cmd, state_topic=st, value_template=tpl, min=0,
                max=min(255, f.max_length), icon="mdi:form-textbox")
        elif f.type == "choice":
            ent("select", f"f_{f.id}", f.label, command_topic=cmd, state_topic=st, value_template=tpl,
                options=list(f.choices), icon="mdi:form-dropdown")
        else:
            ent("sensor", f"f_{f.id}", f.label, state_topic=st, value_template=tpl, json_attributes_topic=st,
                json_attributes_template=f"{{{{ {{'rows': value_json['{f.id}.rows']}} | tojson }}}}",
                icon="mdi:format-list-bulleted")
            ent("text", f"add_{f.id}", f"{f.label}: add", command_topic=n.b_entity_set(d.source, d.id, f"{f.id}.add"),
                min=0, max=255, icon="mdi:playlist-plus")
            button(f"remove_{f.id}", f"{f.id}.remove", f"{f.label}: remove last", "mdi:playlist-remove")
    if d.score is not None:
        if d.score.clock != "none":
            ent("sensor", "clock", "Clock", state_topic=st, value_template="{{ value_json['clock'] }}",
                icon="mdi:timer-outline")
            for word, icon in (("start", "mdi:play"), ("stop", "mdi:pause"), ("reset", "mdi:restart")):
                ent("button", f"clock_{word}", f"Clock {word}", command_topic=n.b_entity_set(d.source, d.id, "clock"),
                    payload_press=word.upper(), icon=icon)
        button("next_period", "next_period", f"Next {d.score.period.lower()}", "mdi:skip-next")
    if d.counter:  # #818: a number for the buttons, or a typed one
        ent("sensor", "called", "Now serving", state_topic=st,
            value_template="{{ value_json['called'] if value_json['called'] else 'None' }}", icon="mdi:bell-ring")
        for action, label, pick, icon in (("order", "New order", "New order: number", "mdi:receipt-text-plus"),
                                          ("call", "Next ready", "Ready: number", "mdi:bell-ring"),
                                          ("collect", "Collected", "Collected: number", "mdi:check")):
            button(action, action, label, icon)
            ent("text", f"{action}_number", pick, command_topic=n.b_entity_set(d.source, d.id, action),
                min=0, max=4, pattern="^[0-9]{0,4}$", icon=icon)
    button("undo", "undo", "Undo", "mdi:undo")
    button("reset", "reset", "Reset", "mdi:restart")


def board_messages(config: Config, engine: Any) -> list[Message]:
    """One retained state document per board: ``{field: value}``; a list is its number of rows, with the first rows
    under ``<field>.rows``."""
    n = Names.of(config)
    out: list[Message] = []
    for d in board_defs(config):
        doc: dict[str, Any] = {}
        for f in d.fields:
            v = engine.public_value(d, f)
            if f.type == "list":
                doc[f.id], doc[f"{f.id}.rows"] = len(v), v[:BOARD_ATTR_ROWS]
            else:
                doc[f.id] = v
        if d.score is not None and d.score.clock != "none":  # the word, not the ticking time
            state = engine.clock_state(d).get("state")
            doc["clock"] = {"running": "running", "paused": "stopped"}.get(state, "ready")
        if d.counter:  # the newest ready number while it is still on the board
            called = str(engine.clock_state(d).get("called") or "")
            doc["called"] = called if called in [r[0] for r in engine.value(d, d.field_def("ready"))] else None
        out.append((n.b_state(d.source, d.id), json.dumps(doc, sort_keys=True), True))
    return out


def _parse_board(config: Config, src: str, bid: str, entity: str, p: str) -> Command | None:
    """``<instance>/board/<source>/<id>/<entity>/set``: ``<field>`` sets it, ``<field>.up|.down`` step it,
    ``<field>.add|.remove`` change a list, ``undo`` and ``reset`` the whole board."""
    from ttywall.core import counter as C

    d = next((x for x in board_defs(config) if x.source == src and x.id == bid), None)
    if d is None or len(p) > 4000:
        return None
    if d.score is not None and entity == "clock":
        word = p.lower()
        ok = word in ("start", "stop", "toggle", "reset") or (":" in word and len(word) <= 8)
        return Command("board", None, (d.key, "clock", None, word)) if ok else None
    if d.counter and entity in ("order", "call", "collect"):  # PRESS: the next one; digits: that number
        value = None if p.upper() == "PRESS" else C.number(p)
        if value is None and p.upper() != "PRESS":
            return None
        return Command("board", None, (d.key, entity, None, value))
    if d.home is not None and entity in ("done", "swap"):
        return Command("board", None, (d.key, entity, None, p))
    if d.due is not None and entity == "done":
        return Command("board", None, (d.key, entity, None, p)) if p else None
    if entity in ("undo", "reset") or (entity == "next_period" and d.score is not None):
        return Command("board", None, (d.key, entity, None, None)) if p.upper() == "PRESS" else None
    fid, _, op = entity.partition(".")
    f = next((x for x in d.fields if x.id == fid), None)
    if f is None:
        return None
    if op in ("up", "down"):
        ok = f.type == "number" and p.upper() == "PRESS"
        return Command("board", None, (d.key, "inc" if op == "up" else "dec", fid, None)) if ok else None
    if f.type == "list":
        if op == "remove":
            return Command("board", None, (d.key, "remove", fid, None)) if p.upper() == "PRESS" else None
        if op != "add" or not p:
            return None
        row: Any = p
        if p.startswith("["):
            try:
                row = json.loads(p)
            except (ValueError, RecursionError):
                return None
        elif len(f.columns) > 1:
            from ttywall.core import boards as B

            try:
                rows, _notes = B.parse_lines(f, p)
            except B.BoardError:
                return None
            if not rows:
                return None
            row = rows[0]
        return Command("board", None, (d.key, "add", fid, row))
    return Command("board", None, (d.key, "set", fid, p)) if not op else None


QUICK_MINUTES_DEFAULT = 5.0
TIMER_STATUSES = ["idle", "running", "paused", "finished"]


def _timer_entities(n: Names, d: Any, sdev: str, sa: list[dict[str, str]], add: Any) -> None:
    dev = n.timer_device(d.source, d.id)
    block = {"identifiers": [dev], "name": f"{n.instance} timer {d.label}", "manufacturer": "ttywall",
             "model": f"ttywall {d.kind}", "via_device": sdev}
    st = n.t_state(d.source, d.id)

    def ent(component: str, obj: str, name: str, **kw: Any) -> None:
        add(component, dev, block, obj, name, sa, **kw)

    def button(obj: str, name: str, icon: str) -> None:
        ent("button", obj, name, command_topic=n.t_entity_set(d.source, d.id, obj), payload_press="PRESS", icon=icon)

    if d.kind != "stopwatch":
        ent("sensor", "end", "Ends at", state_topic=st, device_class="timestamp", icon="mdi:timer-sand",
            value_template="{% if value_json.end %}{{ value_json.end }}{% else %}None{% endif %}")
        ent("sensor", "remaining", "Remaining", state_topic=st, value_template="{{ value_json.remaining }}",
            device_class="duration", unit_of_measurement="s", state_class="measurement")
        ent("event", "finished", "Finished", state_topic=n.t_event(d.source, d.id), event_types=["finished"],
            icon="mdi:timer-check")
    else:
        ent("sensor", "elapsed", "Elapsed", state_topic=st, value_template="{{ value_json.elapsed }}",
            device_class="duration", unit_of_measurement="s", state_class="measurement")
    ent("sensor", "status", "Status", state_topic=st, value_template="{{ value_json.status }}",
        device_class="enum", options=TIMER_STATUSES, icon="mdi:timer-outline")
    ent("binary_sensor", "running", "Running", state_topic=st, value_template="{{ value_json.running }}",
        payload_on="ON", payload_off="OFF", icon="mdi:timer-play")
    if d.kind == "countdown":
        return
    button("start", "Start", "mdi:play")
    button("pause", "Pause", "mdi:pause")
    button("resume", "Resume", "mdi:play-pause")
    button("cancel", "Reset" if d.kind == "stopwatch" else "Cancel", "mdi:stop")
    if d.kind == "timer":
        ent("number", "minutes", "Minutes", command_topic=n.t_entity_set(d.source, d.id, "minutes"),
            state_topic=n.t_entity_state(d.source, d.id, "minutes"), min=1, max=1440, step=1, mode="box",
            unit_of_measurement="min", icon="mdi:timer-cog-outline")
        button("start_minutes", "Start for minutes", "mdi:timer-play-outline")
    ent("text", "label", "Label", command_topic=n.t_entity_set(d.source, d.id, "label"),
        state_topic=n.t_entity_state(d.source, d.id, "label"), max=60, icon="mdi:label-outline")


def discovery_messages(config: Config, displays: list[str] | None = None,
                       cameras: dict[str, list[str]] | None = None) -> list[Message]:
    """Retained discovery configs for the server device and every display. ``cameras``: the Camera select's options
    per display (``camera_options``); without them the select offers ``none`` only."""
    n = Names.of(config)
    if displays is None:
        displays = list(config.displays)
    out: list[Message] = []
    sdev = n.server_device
    server_device = {"identifiers": [sdev], "name": n.instance, "manufacturer": "ttywall",
                     "model": "ttywall server", "sw_version": __version__}

    def add(component: str, device: str, dev_block: dict[str, Any], obj: str, name: str,
            avail: list[dict[str, str]], **fields: Any) -> None:
        payload: dict[str, Any] = {
            "name": name,
            "unique_id": f"{device}_{obj}",
            "availability": avail,
            "device": dev_block,
            "origin": _origin(),
            **fields,
        }
        if len(avail) > 1:
            payload["availability_mode"] = "all"
        out.append((n.config_topic(component, device, obj), json.dumps(payload, sort_keys=True), True))

    sa = [{"topic": n.availability}]

    def sensor(obj: str, name: str, key: str, **kw: Any) -> None:
        add("sensor", sdev, server_device, obj, name, sa, state_topic=n.state,
            value_template=f"{{{{ value_json.{key} }}}}", **kw)

    sensor("problems", "Problems", "problems", icon="mdi:alert-circle-outline",
           state_class="measurement",
           json_attributes_topic=n.state,
           json_attributes_template="{{ {'top': value_json.top} | tojson }}")
    sensor("critical", "Critical problems", "critical", state_class="measurement", icon="mdi:alert-octagon")
    sensor("warnings", "Warnings", "warnings", state_class="measurement", icon="mdi:alert")
    sensor("acknowledged", "Acknowledged", "acknowledged", state_class="measurement", icon="mdi:check-circle-outline")
    sensor("top_problem", "Top problem", "top_problem", icon="mdi:alert-decagram-outline")
    sensor("stale_sources", "Stale sources", "stale_sources", state_class="measurement",
           icon="mdi:timer-sand",
           json_attributes_topic=n.state,
           json_attributes_template="{{ {'names': value_json.stale_names} | tojson }}")
    add("binary_sensor", sdev, server_device, "problem", "Problem", sa, state_topic=n.state,
        value_template="{{ value_json.problem }}", payload_on="ON", payload_off="OFF", device_class="problem")
    add("button", sdev, server_device, "ack_all", "Acknowledge all", sa,
        command_topic=n.entity_set("ack_all"), payload_press="PRESS", icon="mdi:check-all")
    add("switch", sdev, server_device, "mute", "Mute", sa, command_topic=n.entity_set("mute"),
        state_topic=n.entity_state("mute"), payload_on="ON", payload_off="OFF", state_on="ON",
        state_off="OFF", json_attributes_topic=n.state,
        json_attributes_template="{{ {'until': value_json.muted_until} | tojson }}",
        icon="mdi:bell-off")
    add("number", sdev, server_device, "mute_minutes", "Mute minutes", sa,
        command_topic=n.entity_set("mute_minutes"), state_topic=n.entity_state("mute_minutes"),
        min=MUTE_MIN, max=MUTE_MAX, step=5, mode="box", unit_of_measurement="min", icon="mdi:timer-outline")
    sensor("messages", "Messages", "messages", state_class="measurement", icon="mdi:message-text-outline")
    # message board (#130): a text entity takes plain text or JSON {text, title, severity, ttl, target, flash}
    add("text", sdev, server_device, "message", "Message", sa, command_topic=n.entity_set("message"),
        state_topic=n.entity_state("message"), max=255, icon="mdi:message-text")
    add("button", sdev, server_device, "clear_messages", "Clear messages", sa,
        command_topic=n.entity_set("clear_messages"), payload_press="PRESS", icon="mdi:message-off")
    add("switch", sdev, server_device, "flashing", "Flashing", sa, command_topic=n.entity_set("flashing"),
        state_topic=n.entity_state("flashing"), payload_on="ON", payload_off="OFF", icon="mdi:flash-alert")

    if has_timer_source(config):   # the quick timer: label + minutes + button on the server device
        add("text", sdev, server_device, "quick_label", "Quick timer label", sa,
            command_topic=n.entity_set("quick_label"), state_topic=n.entity_state("quick_label"), max=60,
            icon="mdi:label-outline")
        add("number", sdev, server_device, "quick_minutes", "Quick timer minutes", sa,
            command_topic=n.entity_set("quick_minutes"), state_topic=n.entity_state("quick_minutes"),
            min=1, max=1440, step=1, mode="box", unit_of_measurement="min", icon="mdi:timer-cog-outline")
        add("button", sdev, server_device, "quick_start", "Start quick timer", sa,
            command_topic=n.entity_set("quick_start"), payload_press="PRESS", icon="mdi:timer-plus-outline")
    for td in timer_defs(config):
        _timer_entities(n, td, sdev, sa, add)
    for bd in board_defs(config):
        _board_entities(n, bd, sdev, sa, add)

    for d in displays:
        dev = n.display_device(d)
        dev_block = {"identifiers": [dev], "name": f"{n.instance} {d}", "manufacturer": "ttywall",
                     "model": "ttywall display", "via_device": sdev}
        both = [{"topic": n.availability}, {"topic": n.d_availability(d)}]
        add("binary_sensor", dev, dev_block, "connected", "Connected", sa, state_topic=n.d_state(d),
            value_template="{{ value_json.connected }}", payload_on="ON", payload_off="OFF",
            device_class="connectivity")
        add("switch", dev, dev_block, "screen", "Screen", both, command_topic=n.d_entity_set(d, "screen"),
            state_topic=n.d_entity_state(d, "screen"), payload_on="ON", payload_off="OFF", icon="mdi:monitor")
        add("select", dev, dev_block, "page", "Page", both, command_topic=n.d_entity_set(d, "page"),
            state_topic=n.d_entity_state(d, "page"), options=page_options(config, d) or [""],
            icon="mdi:book-open-page-variant")
        if config.dashboards:
            add("select", dev, dev_block, "dashboard", "Dashboard", both, command_topic=n.d_entity_set(d, "dashboard"),
                state_topic=n.d_entity_state(d, "dashboard"), options=list(config.dashboards), icon="mdi:view-dashboard")
        add("select", dev, dev_block, "theme", "Theme", both, command_topic=n.d_entity_set(d, "theme"),
            state_topic=n.d_entity_state(d, "theme"), options=config.theme_names(), icon="mdi:palette")
        add("select", dev, dev_block, "night", "Night look", both, command_topic=n.d_entity_set(d, "night"),
            state_topic=n.d_entity_state(d, "night"), options=["off", "red"], icon="mdi:weather-night")
        add("number", dev, dev_block, "brightness", "Brightness", both, command_topic=n.d_entity_set(d, "brightness"),
            state_topic=n.d_entity_state(d, "brightness"), min=10, max=100, step=1, mode="slider",
            unit_of_measurement="%", icon="mdi:brightness-6")
        add("select", dev, dev_block, "mode", "Display mode", both, command_topic=n.d_entity_set(d, "mode"),
            state_topic=n.d_entity_state(d, "mode"), options=["text", "graphics"], icon="mdi:monitor-shimmer",
            entity_category="config")
        add("select", dev, dev_block, "bell", "Bell on critical", both, command_topic=n.d_entity_set(d, "bell"),
            state_topic=n.d_entity_state(d, "bell"), options=["off", "once", "repeat"], icon="mdi:bell-ring",
            entity_category="config")
        add("select", dev, dev_block, "screensaver", "Screensaver", both, command_topic=n.d_entity_set(d, "screensaver"),
            state_topic=n.d_entity_state(d, "screensaver"), options=list(ss_styles(config.pages)), icon="mdi:monitor-star",
            entity_category="config")
        for ent_, label, mx in (("ss_after", "Screensaver after", 1440), ("ss_resume_after", "Screensaver resume after", 1440)):
            add("number", dev, dev_block, ent_, f"{label} (minutes)", both, command_topic=n.d_entity_set(d, ent_),
                state_topic=n.d_entity_state(d, ent_), min=0, max=mx, step=1, mode="box", unit_of_measurement="min",
                icon="mdi:timer-sand", entity_category="config")
        add("switch", dev, dev_block, "ss_blocked_acked", "Screensaver blocked by acknowledged problems", both,
            command_topic=n.d_entity_set(d, "ss_blocked_acked"), state_topic=n.d_entity_state(d, "ss_blocked_acked"),
            payload_on="ON", payload_off="OFF", icon="mdi:monitor-off", entity_category="config")
        # the finer screensaver options (#556): registered but disabled until someone turns them on in Home Assistant
        add("select", dev, dev_block, "ss_interrupt_on", "Screensaver ended by", both,
            command_topic=n.d_entity_set(d, "ss_interrupt_on"), state_topic=n.d_entity_state(d, "ss_interrupt_on"),
            options=list(SS_INTERRUPTS), icon="mdi:monitor-off", entity_category="config", enabled_by_default=False)
        add("text", dev, dev_block, "ss_playlist", "Screensaver playlist", both,
            command_topic=n.d_entity_set(d, "ss_playlist"), state_topic=n.d_entity_state(d, "ss_playlist"),
            min=0, max=255, icon="mdi:playlist-play", entity_category="config", enabled_by_default=False)
        add("number", dev, dev_block, "ss_every", "Screensaver change every (minutes)", both,
            command_topic=n.d_entity_set(d, "ss_every"), state_topic=n.d_entity_state(d, "ss_every"), min=0, max=1440,
            step=1, mode="box", unit_of_measurement="min", icon="mdi:timer-sand", entity_category="config",
            enabled_by_default=False)
        add("switch", dev, dev_block, "ss_allow_heavy", "Screensaver heavy ones allowed", both,
            command_topic=n.d_entity_set(d, "ss_allow_heavy"), state_topic=n.d_entity_state(d, "ss_allow_heavy"),
            payload_on="ON", payload_off="OFF", icon="mdi:fire", entity_category="config", enabled_by_default=False)
        for part, label in (("from", "Bell quiet from"), ("to", "Bell quiet to")):
            add("text", dev, dev_block, f"bell_quiet_{part}", label, both, command_topic=n.d_entity_set(d, f"bell_quiet_{part}"),
                state_topic=n.d_entity_state(d, f"bell_quiet_{part}"), min=0, max=5, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$|^$",
                icon="mdi:bell-sleep", entity_category="config")
        add("select", dev, dev_block, "bell_quiet_mode", "Bell in quiet hours", both,
            command_topic=n.d_entity_set(d, "bell_quiet_mode"), state_topic=n.d_entity_state(d, "bell_quiet_mode"),
            options=["off", "once"], icon="mdi:bell-sleep", entity_category="config")
        add("switch", dev, dev_block, "lock_vt", "Lock console switching", both,
            command_topic=n.d_entity_set(d, "lock_vt"), state_topic=n.d_entity_state(d, "lock_vt"),
            payload_on="ON", payload_off="OFF", icon="mdi:keyboard-off", entity_category="config")
        add("switch", dev, dev_block, "motion", "Pixel motion", both,
            command_topic=n.d_entity_set(d, "motion"), state_topic=n.d_entity_state(d, "motion"),
            payload_on="ON", payload_off="OFF", icon="mdi:animation-play", entity_category="config")
        add("select", dev, dev_block, "camera", "Camera", both, command_topic=n.d_entity_set(d, "camera"),
            state_topic=n.d_entity_state(d, "camera"), options=(cameras or {}).get(d) or ["none"],
            icon="mdi:cctv")
        add("text", dev, dev_block, "message", "Message", both, command_topic=n.d_entity_set(d, "message"),
            state_topic=n.d_entity_state(d, "message"), max=255, icon="mdi:message-text")
        add("switch", dev, dev_block, "schedules", "Schedules", both, command_topic=n.d_entity_set(d, "schedules"),
            state_topic=n.d_entity_state(d, "schedules"), payload_on="ON", payload_off="OFF",
            icon="mdi:calendar-clock")
        add("button", dev, dev_block, "next_page", "Next page", both,
            command_topic=n.d_entity_set(d, "next_page"), payload_press="PRESS", icon="mdi:page-next")
        add("button", dev, dev_block, "prev_page", "Previous page", both,
            command_topic=n.d_entity_set(d, "prev_page"), payload_press="PRESS", icon="mdi:page-previous")
        if config.dashboards:
            add("button", dev, dev_block, "next_dashboard", "Next dashboard", both,
                command_topic=n.d_entity_set(d, "next_dashboard"), payload_press="PRESS", icon="mdi:view-dashboard")
            add("button", dev, dev_block, "prev_dashboard", "Previous dashboard", both,
                command_topic=n.d_entity_set(d, "prev_dashboard"), payload_press="PRESS", icon="mdi:view-dashboard")
        add("select", dev, dev_block, "console_rotate", "Screen rotation", both,
            command_topic=n.d_entity_set(d, "console_rotate"), state_topic=n.d_entity_state(d, "console_rotate"),
            options=[*ROTATIONS, ROTATION_UNSUPPORTED], icon="mdi:screen-rotation", entity_category="config")
        add("switch", dev, dev_block, "rotate", "Rotate pages", both,
            command_topic=n.d_entity_set(d, "rotate"), state_topic=n.d_entity_state(d, "rotate"),
            payload_on="ON", payload_off="OFF", icon="mdi:rotate-right")
        add("button", dev, dev_block, "identify", "Identify", both,
            command_topic=n.d_entity_set(d, "identify"), payload_press="PRESS", icon="mdi:identifier")
        add("button", dev, dev_block, "reset_radar_view", "Reset radar view", both,
            command_topic=n.d_entity_set(d, "reset_radar_view"), payload_press="PRESS", icon="mdi:radar")
        add("sensor", dev, dev_block, "size", "Size", both, state_topic=n.d_state(d),
            value_template="{{ value_json.size }}", entity_category="diagnostic")
        add("sensor", dev, dev_block, "pi_temperature", "Pi temperature", both, state_topic=n.d_state(d),
            value_template="{{ value_json.temperature }}", device_class="temperature",
            unit_of_measurement="°C", state_class="measurement", entity_category="diagnostic")
        add("binary_sensor", dev, dev_block, "keyboard_active", "Keyboard active", both, state_topic=n.d_state(d),
            value_template="{{ value_json.keyboard_active }}", payload_on="ON", payload_off="OFF",
            device_class="occupancy", icon="mdi:keyboard")
        add("binary_sensor", dev, dev_block, "screensaver_showing", "Screensaver showing", both, state_topic=n.d_state(d),
            value_template="{{ value_json.screensaver_showing }}", payload_on="ON", payload_off="OFF",
            icon="mdi:monitor-star")
        add("binary_sensor", dev, dev_block, "update_available", "Update available", both, state_topic=n.d_state(d),
            value_template="{{ value_json.update_available }}", payload_on="ON", payload_off="OFF",
            device_class="update", entity_category="diagnostic")
        add("sensor", dev, dev_block, "client_update", "Client update", both, state_topic=n.d_state(d),
            value_template="{{ value_json.client_update }}", entity_category="diagnostic", icon="mdi:update")
        add("button", dev, dev_block, "update_client", "Update client", both,
            command_topic=n.d_entity_set(d, "update_client"), payload_press="PRESS", icon="mdi:download")
        for key, label in (("clock", "Clock check"), ("gateway", "Gateway check"), ("dns", "DNS check")):
            add("binary_sensor", dev, dev_block, f"net_{key}", label, both, state_topic=n.d_state(d),
                value_template="{{ value_json.net_%s }}" % key, payload_on="ON", payload_off="OFF",
                device_class="problem", entity_category="diagnostic")
        add("sensor", dev, dev_block, "clock_skew", "Clock skew", both, state_topic=n.d_state(d),
            value_template="{{ value_json.clock_skew }}", device_class="duration", unit_of_measurement="s",
            state_class="measurement", entity_category="diagnostic", icon="mdi:clock-alert-outline")
        add("sensor", dev, dev_block, "rtt", "Round trip", both, state_topic=n.d_state(d),
            value_template="{{ value_json.rtt_ms }}", device_class="duration", unit_of_measurement="ms",
            state_class="measurement", entity_category="diagnostic", icon="mdi:timer-sand")
        add("sensor", dev, dev_block, "clock_source", "Time service", both, state_topic=n.d_state(d),
            value_template="{{ value_json.clock_source }}", entity_category="diagnostic", icon="mdi:clock-check-outline")
        add("sensor", dev, dev_block, "clock_offset", "Time offset", both, state_topic=n.d_state(d),
            value_template="{{ value_json.clock_offset_ms }}", device_class="duration", unit_of_measurement="ms",
            state_class="measurement", entity_category="diagnostic", icon="mdi:clock-fast")
        add("sensor", dev, dev_block, "clock_synced_ago", "Time since last sync", both, state_topic=n.d_state(d),
            value_template="{{ value_json.clock_synced_ago }}", device_class="duration", unit_of_measurement="s",
            state_class="measurement", entity_category="diagnostic", icon="mdi:clock-check")
        add("sensor", dev, dev_block, "net_link", "Network link", both, state_topic=n.d_state(d),
            value_template="{{ value_json.net_link }}", entity_category="diagnostic", icon="mdi:ethernet")
        for key, label, unit, icon in HEALTH_SENSORS:
            dc = HEALTH_DEVICE_CLASS.get(key)
            add("sensor", dev, dev_block, f"health_{key}", label, both, state_topic=n.d_state(d),
                value_template="{{ value_json.health_%s }}" % key, entity_category="diagnostic", icon=icon,
                state_class="measurement", **({"unit_of_measurement": unit} if unit else {}),
                **({"device_class": dc} if dc else {}))
        add("binary_sensor", dev, dev_block, "undervoltage", "Under-voltage", both, state_topic=n.d_state(d),
            value_template="{{ value_json.undervoltage }}", payload_on="ON", payload_off="OFF",
            device_class="problem", entity_category="diagnostic")
    for w in config.walls.values():
        if not w.enabled:
            continue
        dev = n.wall_device(w.id)
        wblock = {"identifiers": [dev], "name": f"{n.instance} wall {w.id}", "manufacturer": "ttywall",
                  "model": "ttywall video wall", "via_device": sdev}
        add("switch", dev, wblock, "screen", "Screen", sa, command_topic=n.w_entity_set(w.id, "screen"),
            state_topic=n.w_entity_state(w.id, "screen"), payload_on="ON", payload_off="OFF", icon="mdi:monitor-multiple")
        add("select", dev, wblock, "page", "Page", sa, command_topic=n.w_entity_set(w.id, "page"),
            state_topic=n.w_entity_state(w.id, "page"), options=wall_page_options(config, w) or [""],
            icon="mdi:book-open-page-variant")
        add("button", dev, wblock, "next_page", "Next page", sa,
            command_topic=n.w_entity_set(w.id, "next_page"), payload_press="PRESS", icon="mdi:page-next")
        add("button", dev, wblock, "prev_page", "Previous page", sa,
            command_topic=n.w_entity_set(w.id, "prev_page"), payload_press="PRESS", icon="mdi:page-previous")
        add("button", dev, wblock, "identify", "Identify", sa,
            command_topic=n.w_entity_set(w.id, "identify"), payload_press="PRESS", icon="mdi:identifier")
        add("switch", dev, wblock, "rotate", "Rotation", sa, command_topic=n.w_entity_set(w.id, "rotate"),
            state_topic=n.w_entity_state(w.id, "rotate"), payload_on="ON", payload_off="OFF", icon="mdi:rotate-right")
        add("sensor", dev, wblock, "members_connected", "Members connected", sa, state_topic=n.w_state(w.id),
            value_template="{{ value_json.connected }}", state_class="measurement", icon="mdi:monitor-multiple",
            json_attributes_topic=n.w_state(w.id),
            json_attributes_template="{{ {'members': value_json.members, 'size': value_json.size} | tojson }}")
    return out


# ---- state -----------------------------------------------------------------------


def _iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _onoff(b: bool) -> str:
    return "ON" if b else "OFF"


def _status_screen(v: Any, store: Store, display: str) -> bool:
    s = getattr(v, "status", None) or {}
    val = s.get("screen")
    if isinstance(val, bool):
        return val
    if isinstance(val, str) and val.lower() in ("on", "off"):
        return val.lower() == "on"
    if v is not None:
        return bool(getattr(v, "screen_on", True))
    return bool(store.display_state(display).get("screen", True))


def _throttled_bits(th: Any) -> int | None:
    """``throttled`` from an S frame: int raw bits (docs/wire.md), a numeric
    string, or the older ``{"raw": "0x50005", ...}`` dict form."""
    if isinstance(th, Mapping):
        if "raw" in th:
            return _throttled_bits(th["raw"])
        if isinstance(th.get("under_voltage"), bool):
            return 0x1 if th["under_voltage"] else 0
        return None
    if isinstance(th, str):
        try:
            return int(th, 0)
        except ValueError:
            return None
    if isinstance(th, int) and not isinstance(th, bool):
        return th
    return None


# (key, name, unit, icon) of the diagnostic sensors made from the health a display reports (#16)
HEALTH_SENSORS = (("cpu_pct", "CPU", "%", "mdi:cpu-64-bit"), ("load1", "Load (1 min)", None, "mdi:gauge"),
                  ("mem_pct", "Memory used", "%", "mdi:memory"), ("disk_pct", "Disk used", "%", "mdi:harddisk"),
                  ("host_uptime", "Device uptime", "s", "mdi:timer-outline"),
                  ("wifi_dbm", "Wi-Fi signal", "dBm", "mdi:wifi"))
HEALTH_DEVICE_CLASS = {"host_uptime": "duration", "wifi_dbm": "signal_strength"}


def _health_values(status: Mapping[str, Any]) -> dict[str, Any]:
    """``health_<key>`` state values; None (unknown in Home Assistant) for what the display did not report."""
    extra = status.get("health") if isinstance(status.get("health"), Mapping) else {}
    out: dict[str, Any] = {}
    for key, _l, _u, _i in HEALTH_SENSORS:
        v = status.get(key, extra.get(key))
        out[f"health_{key}"] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return out


def _undervoltage(status: Mapping[str, Any]) -> bool:
    """Under-voltage *now* (bit 0 of ``vcgencmd get_throttled``)."""
    bits = _throttled_bits(status.get("throttled"))
    if bits is not None:
        return bool(bits & 0x1)
    return bool(status.get("undervoltage", False))


def _temperature(status: Mapping[str, Any]) -> float | None:
    for key in ("temp_c", "temp", "temperature"):  # temp_c is the documented key
        t = status.get(key)
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t == t:
            return float(t)
    return None


def _net_checks(status: Mapping[str, Any]) -> dict[str, Any]:
    """The display's network checks (#364) as state keys: ``net_clock``/``net_gateway``/``net_dns`` are ON when the check
    FAILED (problem class), ``net_link`` is the link text. None (unknown in Home Assistant) when the display did not report
    the value; the caller passes an empty status while offline, the values would be out of date."""
    net = status.get("net")
    net = net if isinstance(net, Mapping) else {}
    out: dict[str, Any] = {}
    for k in ("clock", "gateway", "dns"):
        ok = net.get(k)
        out[f"net_{k}"] = _onoff(not ok) if isinstance(ok, bool) else None
    link = net.get("link")
    out["net_link"] = link if isinstance(link, str) and link else None
    src = net.get("clock_source")
    out["clock_source"] = src if isinstance(src, str) and src else None
    for k in ("clock_offset_ms", "clock_synced_ago"):
        v = net.get(k)
        out[k] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return out


def _rtt_ms(status: Mapping[str, Any]) -> int | None:
    """The heartbeat round trip in whole ms (#427); None while offline or not reported."""
    v = status.get("rtt_ms")
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None


def _clock_skew(status: Mapping[str, Any]) -> float | None:
    """Device clock minus the server's, whole seconds (#376: the 0.1 s jitter of each status frame would make a new
    state message every time); None while offline or not reported."""
    v = status.get("clock_skew")
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _client_outdated(registry: Any, display: str) -> bool:
    """The connected client differs from the one this server serves (#154); off while offline or unknown."""
    fn = getattr(registry, "client_update", None) if registry is not None else None
    upd = fn(display) if fn else None
    return bool(upd and upd.get("outdated"))


def _client_update_text(registry: Any, display: str) -> str:
    """#279: what the last client update of a connected display did; "none" otherwise."""
    fn = getattr(registry, "update_status", None) if registry is not None else None
    return update_text(fn(display) if fn else None) or "none"


def _quant(sec: float) -> int:
    """Seconds as published to Home Assistant: exact in the last minute, to 10 s up to ten minutes, else to the minute
    (the ``Ends at`` sensor carries the exact moment), so a running timer does not publish every second."""
    s = max(0, int(math.ceil(sec - 1e-9)))
    if s <= 60:
        return s
    step = 10 if s <= 600 else 60
    return int(math.ceil(s / step) * step)


def timer_messages(config: Config, engine: Any, minutes: Mapping[str, float], quick: tuple[str, float]) -> list[Message]:
    from ttywall.core import timers as T

    n = Names.of(config)
    out: list[Message] = []
    now = engine.clock()
    defs = timer_defs(config)
    if has_timer_source(config):
        out.append((n.entity_state("quick_label"), quick[0], True))
        out.append((n.entity_state("quick_minutes"), f"{quick[1]:g}", True))
    for d in defs:
        try:
            engine.get(d.key)
        except T.TimerError:
            continue   # the source has not started yet
        r = engine.row(d, now)
        v = T.describe(r, now)
        doc: dict[str, Any] = {"status": v["state"], "running": _onoff(v["state"] == "running"), "label": r["label"]}
        if d.kind == "stopwatch":
            doc["elapsed"] = int(v["value"]) if v["value"] < 60 else int(v["value"]) // 10 * 10
        else:
            doc["remaining"] = _quant(v["value"])
            doc["end"] = _iso(r["end"]) if v["state"] == "running" and r.get("end") else None
        out.append((n.t_state(d.source, d.id), json.dumps(doc, sort_keys=True), False))
        if d.kind == "timer":
            m = minutes.get(d.key, timer_minutes_default(d))
            out.append((n.t_entity_state(d.source, d.id, "minutes"), f"{m:g}", True))
        if d.kind != "countdown":
            out.append((n.t_entity_state(d.source, d.id, "label"), str(r["label"]), True))
    return out


def state_messages(config: Config, store: Store, registry: Any, mute_minutes: float, timers: Any = None,
                   timer_minutes: Mapping[str, float] | None = None,
                   quick: tuple[str, float] = ("Timer", QUICK_MINUTES_DEFAULT),
                   boards: Any = None) -> list[Message]:
    """Current state for every topic (availability excluded). Retained flag set
    for command-backed entities only."""
    n = Names.of(config)
    out: list[Message] = []
    counts = store.counts()
    problems = store.problems()
    open_ = [p for p in problems if not p.acked]
    top = open_[0] if open_ else None
    stale = []
    for sid in store.source_ids():
        st = store.view(sid).status
        if st.state is SourceState.FRESH:
            continue
        if st.last_ok is not None or st.state is not SourceState.STALE:
            stale.append(sid)  # never-reported sources in startup grace are not stale
    state = {
        "problems": counts["unacked"],
        "critical": counts["crit"],
        "warnings": counts["warn"],
        "acknowledged": counts["acked"],
        "top_problem": f"{top.source_id}: {top.title}" if top else "none",
        "problem": _onoff(bool(open_)),
        "stale_sources": len(stale),
        "stale_names": stale,
        "messages": len(store.messages.active()),
        "muted_until": _iso(store.muted_until),
        "top": [
            {"severity": p.severity.label, "source": p.source_id, "title": p.title, "since": _iso(p.since)}
            for p in open_[:10]
        ],
    }
    out.append((n.state, json.dumps(state), False))
    out.append((n.entity_state("mute"), _onoff(store.is_muted), True))
    out.append((n.entity_state("mute_minutes"), f"{mute_minutes:g}", True))
    out.append((n.entity_state("flashing"), _onoff(store.flashing_enabled), True))
    live = store.messages.active()
    out.append((n.entity_state("message"), live[0].text[:255] if live else "", True))

    for d in config.displays:
        v = registry.get(d) if registry is not None else None
        status = (getattr(v, "status", None) or {}) if v is not None else {}
        ds = store.display_state(d)
        wall = wall_of(config.walls, d)
        lead_ds = store.display_state(wall.lead) if wall is not None else ds
        pages = config.page_names_for(d, dashboard=lead_ds.get("dashboard"))
        if wall is not None and wall.page and wall.page not in pages:
            pages = [*pages, wall.page]
        page = getattr(v, "page", None) if v is not None else ds.get("page")
        if page not in pages:
            page = pages[0] if pages else ""
        size = f"{v.cols}x{v.rows}" if v is not None else "unknown"
        dstate = {
            "connected": _onoff(v is not None),
            "size": size,
            "temperature": _temperature(status),
            "undervoltage": _onoff(_undervoltage(status)),
            "keyboard_active": _onoff(bool(registry is not None and getattr(registry, "keyboard_active", None)
                                           and registry.keyboard_active(d))),
            "screensaver_showing": _onoff(bool(registry is not None and getattr(registry, "screensaver_showing", None)
                                               and registry.screensaver_showing(d))),
            "update_available": _onoff(_client_outdated(registry, d)),
            "client_update": _client_update_text(registry, d),
            "clock_skew": _clock_skew(status if v is not None else {}),
            "rtt_ms": _rtt_ms(status if v is not None else {}),
            **_net_checks(status if v is not None else {}),
            **_health_values(status if v is not None else {}),
        }
        out.append((n.d_availability(d), "online" if v is not None else "offline", True))
        out.append((n.d_state(d), json.dumps(dstate), False))
        out.append((n.d_entity_state(d, "screen"), _onoff(_status_screen(v, store, d)), True))
        out.append((n.d_entity_state(d, "page"), page, True))
        out.append((n.d_entity_state(d, "rotate"), _onoff(bool(getattr(v, "rotating", False))), True))
        turned = registry.console_rotation_of(d) if registry is not None and hasattr(registry, "console_rotation_of") else None
        out.append((n.d_entity_state(d, "console_rotate"), ROTATION_UNSUPPORTED if turned is None else ROTATIONS[turned], True))
        dash = effective_dashboard(config, ds, d)
        if dash is not None:
            out.append((n.d_entity_state(d, "dashboard"), dash.id, True))
        theme = effective_theme_name(config, ds, d)
        if theme in config.theme_names():
            out.append((n.d_entity_state(d, "theme"), theme, True))
        out.append((n.d_entity_state(d, "mode"), effective_mode(config, ds, d), True))
        lk = effective_look(config, ds, d)
        out.append((n.d_entity_state(d, "night"), lk.night, True))
        out.append((n.d_entity_state(d, "brightness"), str(lk.brightness), True))
        out.append((n.d_entity_state(d, "bell"), effective_bell(config, ds, d), True))
        style = ss_effective(config, ds, d)[0]
        if ss_page_of(style) and style not in ss_styles(config.pages):
            style = "off"  # a deleted page: the select has no such option, and the display shows no saver
        out.append((n.d_entity_state(d, "screensaver"), style, True))
        sset = ss_settings(config, d, ds)
        out.append((n.d_entity_state(d, "ss_after"), f"{sset.after:g}", True))
        out.append((n.d_entity_state(d, "ss_resume_after"), f"{sset.resume_after:g}", True))
        out.append((n.d_entity_state(d, "ss_blocked_acked"), _onoff("acked" in sset.blocked_by), True))
        out.append((n.d_entity_state(d, "ss_interrupt_on"), ss_interrupt_label(sset.interrupt_on), True))
        out.append((n.d_entity_state(d, "ss_playlist"), ss_playlist_text(sset.playlist), True))
        out.append((n.d_entity_state(d, "ss_every"), f"{sset.every:g}", True))
        out.append((n.d_entity_state(d, "ss_allow_heavy"), _onoff(sset.allow_heavy), True))
        # each part on its own (override, else the setting), so a "from" set before any "to" shows what was set (#442)
        base = getattr(config.displays.get(d), "bell_quiet", None)
        for qi, part in ((0, "from"), (1, "to")):
            raw = ds.get(f"bell_quiet_{part}")
            out.append((n.d_entity_state(d, f"bell_quiet_{part}"), str(raw) if raw else fmt_hhmm(base[qi]) if base else "", True))
        q_mode = ds.get("bell_quiet_mode")
        out.append((n.d_entity_state(d, "bell_quiet_mode"), q_mode if q_mode in ("off", "once") else base[2] if base else "off", True))
        out.append((n.d_entity_state(d, "lock_vt"), _onoff(effective_vt_lock(config, ds, d)), True))
        out.append((n.d_entity_state(d, "motion"), _onoff(effective_motion(config, ds, d)), True))
        out.append((n.d_entity_state(d, "schedules"), _onoff(schedules_enabled(config, ds, d)), True))
        shown = registry.camera_of(d) if registry is not None and hasattr(registry, "camera_of") else None
        out.append((n.d_entity_state(d, "camera"), shown or "none", True))
        dash_id = dash.id if dash is not None else None
        mine = [m for m in live if m.matches(d, dash_id)]
        out.append((n.d_entity_state(d, "message"), mine[0].text[:255] if mine else "", True))
    for w in config.walls.values():
        if not w.enabled:
            continue
        vs = [(d, registry.get(d) if registry is not None else None) for d in w.members()]
        live = [(d, v) for d, v in vs if v is not None]
        lay = registry.wall_layout(w) if registry is not None and hasattr(registry, "wall_layout") else None
        wstate = {"connected": len(live), "members": [d for d, _ in live],
                  "size": f"{lay.cols}x{lay.rows}" if lay else "unknown"}
        out.append((n.w_state(w.id), json.dumps(wstate), False))
        on = all(_status_screen(v, store, d) for d, v in live) if live else bool(store.display_state(w.lead).get("screen", True))
        out.append((n.w_entity_state(w.id, "screen"), _onoff(on), True))
        driver = live[0][1] if live else None
        opts = wall_page_options(config, w)
        page = w.page or getattr(driver, "page", None) or store.display_state(w.lead).get("page") or ""
        out.append((n.w_entity_state(w.id, "page"), page if page in opts else (opts[0] if opts else ""), True))
        rot = getattr(driver, "rotating", None)
        if rot is None:
            rot = bool(store.display_state(w.lead).get("rotate", False))
        out.append((n.w_entity_state(w.id, "rotate"), _onoff(bool(rot) and not w.page), True))
    if timers is not None:
        out += timer_messages(config, timers, timer_minutes or {}, quick)
    if boards is not None:
        out += board_messages(config, boards)
    return out


# ---- commands --------------------------------------------------------------------


@dataclass(frozen=True)
class Command:
    name: str  # screen, page, next_page, prev_page, rotate, identify, dashboard, theme, schedules, ack_all, mute, ...
    display: str | None
    value: Any = None


def _bool(payload: str) -> bool | None:
    p = payload.strip().upper()
    return True if p == "ON" else False if p == "OFF" else None


def parse_command(config: Config, topic: str, payload: str) -> Command | None:
    """Map a command topic + payload to a Command, or None if unknown/invalid."""
    n = Names.of(config)
    base = f"{n.instance}/"
    if not topic.startswith(base) or not topic.endswith("/set"):
        return None
    parts = topic[len(base):-len("/set")].split("/")
    display: str | None = None
    if len(parts) == 3 and parts[0] == "display":
        display = parts[1]
        if display not in config.displays:
            return None
        entity = parts[2]
        valid = {"screen", "page", "next_page", "prev_page", "next_dashboard", "prev_dashboard", "rotate", "identify", "dashboard", "theme", "schedules", "mode", "night", "brightness", "bell", "screensaver", "ss_after", "ss_resume_after", "ss_blocked_acked", "ss_interrupt_on", "ss_playlist", "ss_every",
                 "ss_allow_heavy", "lock_vt", "motion", "camera", "message",
                 "bell_quiet_from", "bell_quiet_to", "bell_quiet_mode",
                 "reset_radar_view", "update_client", "console_rotate"}
    elif len(parts) == 3 and parts[0] == "wall":
        wall = config.walls.get(parts[1])
        if wall is None or not wall.enabled or parts[2] not in ("screen", "page", "next_page", "prev_page", "rotate", "identify"):
            return None
        p = payload.strip()
        if parts[2] in ("screen", "rotate"):
            b = _bool(p)
            return None if b is None else Command("wall", wall.id, (parts[2], b))
        if parts[2] == "page":
            return Command("wall", wall.id, ("page", p)) if p in wall_page_options(config, wall) else None
        return Command("wall", wall.id, (parts[2], None)) if p.upper() == "PRESS" else None
    elif len(parts) == 4 and parts[0] == "board":
        return _parse_board(config, parts[1], parts[2], parts[3], payload.strip())
    elif len(parts) == 4 and parts[0] == "timer":
        return _parse_timer(config, parts[1], parts[2], parts[3], payload.strip())
    elif len(parts) == 1:
        entity = parts[0]
        valid = {"ack_all", "mute", "mute_minutes", "flashing", "message", "clear_messages",
                 "quick_label", "quick_minutes", "quick_start"}
    else:
        return None
    if entity not in valid:
        return None
    p = payload.strip()
    if entity == "ss_interrupt_on":
        return Command(entity, display, p) if p in SS_INTERRUPTS else None
    if entity == "ss_playlist":
        if not p:
            return Command(entity, display, "")  # empty: back to the configured playlist
        names = ss_parse_playlist(p, config.pages)
        return None if names is None else Command(entity, display, ss_playlist_text(names, 10_000))
    if entity in ("ss_after", "ss_resume_after", "ss_every"):
        try:
            m = float(p)
        except ValueError:
            return None
        return Command(entity, display, m) if 0 <= m <= 1440 and m == m else None
    if entity in ("screen", "rotate", "mute", "flashing", "schedules", "lock_vt", "motion", "ss_blocked_acked",
                  "ss_allow_heavy"):
        b = _bool(p)
        return None if b is None else Command(entity, display, b)
    if entity == "message":
        return _parse_message(display, payload)
    if entity in ("next_page", "prev_page", "next_dashboard", "prev_dashboard", "identify", "reset_radar_view", "update_client", "ack_all", "clear_messages"):
        return Command(entity, display) if p.upper() == "PRESS" else None
    if entity == "page":
        return Command(entity, display, p) if p in page_options(config, display or "") else None
    if entity == "dashboard":
        return Command(entity, display, p) if p in config.dashboards else None
    if entity == "theme":
        return Command(entity, display, p) if p in config.theme_names() else None
    if entity == "console_rotate":
        return Command(entity, display, ROTATIONS.index(p)) if p in ROTATIONS else None
    if entity == "night":
        return Command(entity, display, p) if p in ("off", "red") else None
    if entity == "brightness":
        try:
            b = float(p)
        except ValueError:
            return None
        return Command(entity, display, round(b)) if 10 <= b <= 100 else None
    if entity == "mode":
        return Command(entity, display, p) if p in ("text", "graphics") else None
    if entity == "bell":
        return Command(entity, display, p) if p in ("off", "once", "repeat") else None
    if entity == "screensaver":
        return Command(entity, display, p) if p in ss_styles(config.pages) else None
    if entity in ("bell_quiet_from", "bell_quiet_to"):
        if not p:
            return Command(entity, display, "")  # empty: back to the configured time
        try:
            return Command(entity, display, fmt_hhmm(parse_hhmm(p)))
        except ValueError:
            return None
    if entity == "bell_quiet_mode":
        return Command(entity, display, p) if p in ("off", "once") else None
    if entity == "camera":
        return _parse_camera(display, p)
    if entity == "quick_label":
        return Command(entity, None, p[:60]) if p else None
    if entity == "quick_start":
        return Command(entity, None) if p.upper() == "PRESS" else None
    try:
        m = float(p)
    except ValueError:
        return None
    if entity == "quick_minutes":
        return Command(entity, None, m) if 1 <= m <= 1440 and m == m else None
    if not (MUTE_MIN <= m <= MUTE_MAX) or m != m:
        return None
    return Command("mute_minutes", None, m)


def _parse_message(display: str | None, payload: str) -> Command | None:
    """Plain text is an info message with the default time; a JSON object ``{"text", "title", "severity", "ttl" |
    "until", "target", "flash", "bell"}`` sets the rest (docs/messages.md). On a display's entity the target is that display."""
    p = payload.strip()
    if not p or len(p) > 2000:
        return None
    if p.startswith("{"):
        try:
            doc = json.loads(p)
        except ValueError:
            return None
        if not isinstance(doc, dict) or not isinstance(doc.get("text"), str) \
                or set(doc) - {"text", "title", "severity", "ttl", "until", "target", "flash", "bell"}:
            return None
    else:
        doc = {"text": p}
    if display is not None:
        doc["target"] = f"display:{display}"
    return Command("message", display, doc)


def _parse_timer(config: Config, src: str, tid: str, entity: str, p: str) -> Command | None:
    """``<instance>/timer/<source>/<id>/<entity>/set``: a button press, the minutes number or the label text."""
    d = next((x for x in timer_defs(config) if x.source == src and x.id == tid), None)
    if d is None or d.kind == "countdown":
        return None
    allowed = {"start", "pause", "resume", "cancel", "label"} | ({"minutes", "start_minutes"} if d.kind == "timer" else set())
    if entity not in allowed:
        return None
    if entity == "label":
        return Command("timer", None, (d.key, "label", p[:60])) if p else None
    if entity == "minutes":
        try:
            m = float(p)
        except ValueError:
            return None
        return Command("timer", None, (d.key, "minutes", m)) if 1 <= m <= 1440 else None
    return Command("timer", None, (d.key, entity, None)) if p.upper() == "PRESS" else None


def _parse_camera(display: str | None, p: str) -> Command | None:
    """``none`` clears; a camera name shows it for the default time; ``{"camera": "Front Door", "seconds": 60}`` (what
    an automation publishes) also sets how long (0 = until cleared)."""
    if not p or len(p) > 400:
        return None
    if p.startswith("{"):
        try:
            doc = json.loads(p)
        except ValueError:
            return None
        cam, secs = (doc.get("camera"), doc.get("seconds")) if isinstance(doc, dict) else (None, None)
        if not isinstance(cam, str) or not cam.strip() or (secs is not None and (
                isinstance(secs, bool) or not isinstance(secs, (int, float)))):
            return None
        return Command("camera", display, (cam.strip(), secs))
    return Command("camera", display, (p, None))


# ---- client id and credentials -----------------------------------------------------


def load_client_id(instance: str, data_dir: str | os.PathLike[str] | None) -> str:
    """``ttywall-<instance>-<hex>``; the hex suffix persisted in ``data_dir`` when writable."""
    suffix = None
    f = Path(data_dir) / "mqtt_client_id" if data_dir else None
    if f is not None:
        try:
            s = f.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9a-f]{8}", s):
                suffix = s
        except OSError:
            pass
    if suffix is None:
        suffix = secrets.token_hex(4)
        if f is not None:
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(suffix + "\n", encoding="utf-8")
            except OSError as e:
                log.warning("cannot persist mqtt client id: %s", e.strerror)
    return f"ttywall-{instance}-{suffix}"


def resolve_credentials(mqtt_cfg: Mapping[str, Any], lookup: Any = None) -> tuple[str | None, str | None]:
    """``lookup(config, name)``: the settings store's resolver (file/env keys first,
    then the encrypted value). A stored password that cannot be decrypted is
    "needs re-entry": connect without one (the broker will say why)."""
    if lookup is None:
        return get_value(mqtt_cfg, "username"), get_secret(mqtt_cfg, "password")
    def stored(name: str) -> str | None:
        try:
            return lookup(mqtt_cfg, name)
        except ConfigError:
            raise
        except Exception as e:  # noqa: BLE001 NeedsReentry: the message names the field only
            log.error("mqtt %s: %s", name, e)
            return None

    user = str(mqtt_cfg["username"]) if "username" in mqtt_cfg else stored("username")
    return user, stored("password")


# ---- bridge ----------------------------------------------------------------------


class MqttBridge:
    def __init__(self, config: Config, store: Store, registry: Any = None,
                 controller: Controller | None = None, metrics: Metrics | None = None) -> None:
        self.config = config  # config.mqtt may be None: the bridge then idles until MQTT is configured
        self.store = store
        self.registry = registry
        self.controller: Controller = controller or StoreController(store, registry)
        self.names = Names.of(config)
        self._connected = metrics.gauge("ttywall_mqtt_connected", "1 while connected to the broker") if metrics else None
        self.mute_minutes = float(min(MUTE_MAX, max(MUTE_MIN, store.policy.mute_default / 60)))
        data_dir = config.data_dir or (os.path.dirname(config.state_file) if config.state_file else None)
        self.client_id = load_client_id(self.names.instance, data_dir or None)
        self._last: dict[str, str] = {}
        t = getattr(self.controller, "timers", None)
        self.timers = t if hasattr(t, "add_listener") else None   # core.timers.TimerEngine (#105)
        self.timer_minutes: dict[str, float] = {}   # the "Minutes" numbers (HA sets them, a button starts with them)
        self.quick_label, self.quick_minutes = "Timer", QUICK_MINUTES_DEFAULT
        self._timer_events: list[Any] = []
        if self.timers is not None:
            self.timers.add_listener(self._timer_event)
        self._client: aiomqtt.Client | None = None
        self.connected = False  # shown by the web interface (Settings > MQTT)
        self.last_error: str | None = None  # why the last connection attempt failed (shown on Settings > MQTT)
        self._reconnect = asyncio.Event()  # set: end the running session (connection settings changed)
        self._wake = asyncio.Event()  # set: MQTT was configured while the bridge idled

    # -- config reload --

    @staticmethod
    def connection_signature(config: Config) -> Any:
        """Everything that needs a new connection: broker, port, TLS, credentials (resolved, so a changed stored
        password counts), instance and discovery prefix. None when MQTT is not configured."""
        m = config.mqtt
        if m is None:
            return None
        try:
            user, pw = resolve_credentials(m, config.secret_lookup("settings", "mqtt"))
        except Exception:  # noqa: BLE001  # unreadable now: the session reports it
            user, pw = None, None
        n = Names.of(config)
        return (m.get("host"), m.get("port"), bool(m.get("tls")), m.get("ca_file"), user, pw, n.instance, n.prefix)

    def restart_needed(self, new: Config) -> bool:
        """Connection changes apply live (see reconfigure): never a restart."""
        return False

    async def reconfigure(self, config: Config) -> None:
        """Apply reloaded displays and pages: re-publish discovery (select
        options, new displays), remove discovery of displays that are gone,
        and push fresh state. Connection settings stay (see restart_needed)."""
        old_config = self.config
        old_displays = set(old_config.displays)
        client = self._client
        if self.connection_signature(config) != self.connection_signature(old_config):
            await self._switch_connection(old_config, config, client)
            return
        if config.mqtt is None:
            self.config = config
            return
        self.config = config
        if client is None:
            return  # the next session announces with the new config
        gone = sorted(old_displays - set(config.displays))
        try:
            # every entity that is no longer announced gets an empty retained config (5.1): the displays that are
            # gone, and entities that exist only with some settings (the Dashboard select needs a dashboard)
            new_topics = {t for t, _, _ in discovery_messages(config)}
            old_topics = {t for t, _, _ in discovery_messages(old_config, sorted(old_displays))}
            old_topics |= {t for t, _, _ in discovery_messages(config, gone)}
            for topic in sorted(old_topics - new_topics):
                await client.publish(topic, b"", qos=1, retain=True)
            if gone:
                for d in gone:
                    await client.publish(self.names.d_availability(d), "offline", qos=1, retain=True)
            await self._announce(client)
        except aiomqtt.MqttError as e:
            log.warning("mqtt: re-announce after reload failed: %s", e)

    async def _switch_connection(self, old: Config, new: Config, client: aiomqtt.Client | None) -> None:
        """Connection settings changed: say offline on the old connection (and drop discovery that the old
        instance/prefix announced), then end the session so run() connects with the new settings. unique_ids
        derive from the instance name and stay the same unless that name changes."""
        if client is not None:
            if Names.of(old) != Names.of(new) or new.mqtt is None:
                try:
                    for topic in sorted({t for t, _, _ in discovery_messages(old)} - {t for t, _, _ in
                                                                                     (discovery_messages(new) if new.mqtt else [])}):
                        await asyncio.wait_for(client.publish(topic, b"", qos=1, retain=True), OFFLINE_TIMEOUT)
                except (aiomqtt.MqttError, asyncio.TimeoutError, OSError) as e:
                    log.warning("mqtt: could not remove the old discovery: %s", e)
            await self._publish_offline(client, self.offline_messages(old))
        log.info("mqtt: connection settings changed: %s", "reconnecting" if new.mqtt else "disabled")
        self.config = new
        self.names = Names.of(new)
        if new.mqtt is not None:
            data_dir = new.data_dir or (os.path.dirname(new.state_file) if new.state_file else None)
            self.client_id = load_client_id(self.names.instance, data_dir or None)
        self._reconnect.set()
        self._wake.set()

    # -- command handling (sync, testable without a broker) --

    def handle_message(self, topic: str, payload: bytes | str, retain: bool = False) -> bool:
        if topic == self.names.ha_status:
            return False  # handled by the run loop
        text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
        cmd = parse_command(self.config, topic, text)
        if cmd is None:
            log.warning("ignoring mqtt message on %s (unknown topic or payload)", topic)
            return False
        if retain and cmd.name in ("message", "clear_messages", "board"):
            # a post is not idempotent: a retained command would post again on every reconnect and restart
            log.warning("ignoring retained mqtt %s command on %s (publish it without retain)", cmd.name, topic)
            return False
        c, d, v = self.controller, cmd.display, cmd.value
        try:
            with command_source("MQTT command"):
                self._dispatch(c, cmd, d, v)
        except Exception as e:  # noqa: BLE001
            from ttywall.core.boards import BoardError
            from ttywall.core.camctl import CameraRefused
            from ttywall.core.messages import MessageRefused
            from ttywall.core.timers import TimerError

            if isinstance(e, TimerError):
                log.warning("mqtt timer command refused: %s", e.message)
            elif isinstance(e, BoardError):
                log.warning("mqtt board command refused: %s", e.message)
            elif isinstance(e, CameraRefused):
                log.warning("mqtt camera command refused: %s", e.message)
            elif isinstance(e, MessageRefused):
                log.warning("mqtt message refused: %s", e.message)
            else:
                log.exception("mqtt command %s failed", cmd.name)
            return False
        return True

    def _dispatch(self, c: Controller, cmd: Command, d: str | None, v: Any) -> None:
        if cmd.name == "wall":
            wall = self.config.walls.get(d or "")
            if wall is not None:
                try:
                    c.wall_command(wall, v[0], v[1])  # type: ignore[attr-defined]
                except ValueError as e:
                    log.warning("mqtt wall command refused: %s", e)
        elif cmd.name == "screen":
            c.set_screen(d, v)  # type: ignore[arg-type]
        elif cmd.name == "page":
            c.set_page(d, v)  # type: ignore[arg-type]
        elif cmd.name == "next_page":
            c.next_page(d)  # type: ignore[arg-type]
        elif cmd.name == "prev_page":
            c.prev_page(d)  # type: ignore[arg-type]
        elif cmd.name in ("next_dashboard", "prev_dashboard"):
            names = list(self.config.dashboards)
            if names:
                cur = effective_dashboard(self.config, self.store.display_state(d), d)  # type: ignore[arg-type]
                i = names.index(cur.id) if cur is not None and cur.id in names else -1
                step = 1 if cmd.name == "next_dashboard" else -1
                c.set_dashboard(d, names[(i + step) % len(names)])  # type: ignore[arg-type]
        elif cmd.name == "rotate":
            c.rotate(d, v)  # type: ignore[arg-type]
        elif cmd.name == "identify":
            c.identify(d)  # type: ignore[arg-type]
        elif cmd.name == "reset_radar_view":
            c.reset_radar_view(d)  # type: ignore[arg-type]
        elif cmd.name == "update_client":
            c.update_client(d)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "console_rotate":
            c.console_rotate(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "dashboard":
            c.set_dashboard(d, v)  # type: ignore[arg-type]
        elif cmd.name == "theme":
            c.set_theme(d, v)  # type: ignore[arg-type]
        elif cmd.name == "mode":
            c.set_mode(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "night":
            c.set_night(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "brightness":
            c.set_brightness(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "screensaver":
            c.set_screensaver(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "bell":
            c.set_bell(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name.startswith("bell_quiet_"):
            c.set_bell_quiet(d, cmd.name[len("bell_quiet_"):], v or None)  # type: ignore[arg-type,attr-defined]
        elif cmd.name in ("ss_after", "ss_resume_after", "ss_blocked_acked", "ss_every", "ss_allow_heavy",
                          "ss_interrupt_on"):
            c.set_screensaver_option(d, cmd.name[3:], v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "ss_playlist":
            c.set_screensaver_option(d, cmd.name[3:], v or None)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "lock_vt":
            c.set_vt_lock(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "motion":
            c.set_motion(d, v)  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "schedules":
            c.set_schedules(d, v)  # type: ignore[arg-type]
        elif cmd.name == "camera":
            if v[0].lower() == "none":
                c.clear_camera(d)  # type: ignore[arg-type,attr-defined]
            else:
                c.set_camera(d, v[0], v[1])  # type: ignore[arg-type,attr-defined]
        elif cmd.name == "message":
            doc = dict(v)
            c.post_message(doc.pop("text"), config=self.config, **doc)  # type: ignore[attr-defined]
        elif cmd.name == "clear_messages":
            c.clear_messages()  # type: ignore[attr-defined]
        elif cmd.name == "board":
            key, action, fid, val = v
            c.board_command(key, action, fid, val, origin="mqtt")  # type: ignore[attr-defined]
        elif cmd.name == "timer":
            key, action, val = v
            if action == "minutes":
                self.timer_minutes[key] = val
            elif action == "start_minutes":
                c.timer_command(key, "start", self.timer_minutes.get(key, self._default_minutes(key)) * 60)  # type: ignore[attr-defined]
            else:
                c.timer_command(key, action, val)  # type: ignore[attr-defined]
        elif cmd.name == "quick_label":
            self.quick_label = v
        elif cmd.name == "quick_minutes":
            self.quick_minutes = v
        elif cmd.name == "quick_start":
            c.quick_timer(self.quick_label, self.quick_minutes * 60)  # type: ignore[attr-defined]
        elif cmd.name == "ack_all":
            c.ack_all()
        elif cmd.name == "mute":
            c.mute(self.mute_minutes) if v else c.unmute()
        elif cmd.name == "mute_minutes":
            self.mute_minutes = v
        elif cmd.name == "flashing":
            c.set_flashing(v)

    def _timer_event(self, e: Any) -> None:
        # kept until the next publish; while the broker is away only the last few wait (an event is a moment)
        self._timer_events = (self._timer_events + [e])[-20:]

    def _default_minutes(self, key: str) -> float:
        d = next((x for x in timer_defs(self.config) if x.key == key), None)
        return timer_minutes_default(d) if d is not None else 5.0

    # -- publishing --

    async def _publish_state(self, client: aiomqtt.Client, force: bool = False) -> None:
        if force:
            self._last.clear()
        if self.timers is not None:
            self.timers.tick()   # events of a timer that ended while nothing else ticked
        for topic, payload, retain in state_messages(self.config, self.store, self.registry, self.mute_minutes,
                                                     self.timers, self.timer_minutes,
                                                     (self.quick_label, self.quick_minutes),
                                                     getattr(self.controller, "boards", None)):
            if self._last.get(topic) == payload:
                continue
            self._last[topic] = payload
            await client.publish(topic, payload, qos=1 if retain else 0, retain=retain)
        await self._publish_timer_events(client)

    async def _publish_timer_events(self, client: aiomqtt.Client) -> None:
        """A timer finished: an event for its Home Assistant event entity (configured timers) and one JSON message on
        ``<instance>/timer_event`` for any automation. Not retained: an event is a moment, not a state."""
        events, self._timer_events = self._timer_events, []
        known = {d.key for d in timer_defs(self.config)}
        for e in events:
            doc = json.dumps(e.doc(), sort_keys=True)
            if e.key in known:
                await client.publish(self.names.t_event(e.source, e.id), doc, qos=1, retain=False)
            await client.publish(self.names.timer_events, doc, qos=1, retain=False)

    async def _publish_discovery(self, client: aiomqtt.Client) -> None:
        self._cam_opts, self._plans = camera_options(self.config, self.store), school_plans(self.config)
        for topic, payload, retain in discovery_messages(self.config, cameras=self._cam_opts):
            await client.publish(topic, payload, qos=1, retain=retain)

    async def _announce(self, client: aiomqtt.Client) -> None:
        await self._publish_discovery(client)
        await self._publish_state(client, force=True)

    async def _state_loop(self, client: aiomqtt.Client) -> None:
        v = self.store.version
        checked: tuple[int, Config] | None = None
        while True:
            nv = await self.store.wait_changed(v, POLL)
            if nv != v:
                await asyncio.sleep(DEBOUNCE)
                v = self.store.version
            if checked != (v, self.config):  # these can only change with the store or the config
                checked = (v, self.config)
                if (camera_options(self.config, self.store) != getattr(self, "_cam_opts", None)
                        or school_plans(self.config) != getattr(self, "_plans", None)):
                    await self._publish_discovery(client)   # a camera or a plan appeared or went: a select's options
                    checked = (self.store.version, self.config)
            await self._publish_state(client)

    async def _message_loop(self, client: aiomqtt.Client) -> None:
        async for msg in client.messages:
            topic = str(msg.topic)
            payload = msg.payload if isinstance(msg.payload, (bytes, bytearray)) else str(msg.payload or "").encode()
            if topic == self.names.ha_status:
                if bytes(payload).decode("utf-8", "replace").strip().lower() == "online":
                    log.info("home assistant is online: re-publishing discovery and state")
                    await self._announce(client)
                continue
            self.handle_message(topic, bytes(payload), bool(getattr(msg, "retain", False)))
            await self._publish_state(client)

    def _client_kwargs(self) -> dict[str, Any]:
        m = self.config.mqtt or {}
        user, pw = resolve_credentials(m, self.config.secret_lookup("settings", "mqtt"))
        kw: dict[str, Any] = {
            "hostname": str(m["host"]),
            "port": int(m.get("port", 8883 if m.get("tls") else 1883)),
            "username": user,
            "password": pw,
            "identifier": self.client_id,
            "clean_session": True,
            "keepalive": 30,
            "will": aiomqtt.Will(self.names.availability, "offline", qos=1, retain=True),
        }
        if m.get("tls"):
            ctx = ssl.create_default_context(cafile=m.get("ca_file"))
            kw["tls_context"] = ctx
        return kw

    def offline_messages(self, config: Config | None = None) -> list[Message]:
        """Retained 'offline' for the server and every display (clean shutdown:
        a clean DISCONNECT does not fire the broker's last will)."""
        config = config or self.config
        n = Names.of(config)
        return [(n.availability, "offline", True)] + [
            (n.d_availability(d), "offline", True) for d in config.displays
        ]

    async def _publish_offline(self, client: aiomqtt.Client, messages: list[Message] | None = None) -> None:
        async def go() -> None:
            for topic, payload, retain in (messages if messages is not None else self.offline_messages()):
                await client.publish(topic, payload, qos=1, retain=retain)

        try:
            await asyncio.wait_for(go(), OFFLINE_TIMEOUT)
            log.info("mqtt: published offline availability")
        except (aiomqtt.MqttError, asyncio.TimeoutError, OSError) as e:
            log.warning("mqtt: could not publish offline availability: %s", e)

    async def _watch_reconnect(self) -> None:
        await self._reconnect.wait()

    async def _session(self) -> None:
        self._reconnect.clear()
        async with aiomqtt.Client(**self._client_kwargs()) as client:
            self._client = client
            self._last.clear()
            self.connected = True
            self.last_error = None
            if self._connected:
                self._connected.set(1)
            log.info("mqtt connected as %s", self.client_id)
            n = self.names
            await client.subscribe([(n.ha_status, 1), (f"{n.instance}/+/set", 1), (f"{n.instance}/display/+/+/set", 1),
                                    (f"{n.instance}/wall/+/+/set", 1),
                                    (f"{n.instance}/timer/+/+/+/set", 1),
                                    (f"{n.instance}/board/+/+/+/set", 1)])
            await client.publish(n.availability, "online", qos=1, retain=True)
            await self._announce(client)
            tasks = [asyncio.create_task(self._message_loop(client)), asyncio.create_task(self._state_loop(client)),
                     asyncio.create_task(self._watch_reconnect())]
            cancelled = False
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    t.result()
            except asyncio.CancelledError:
                cancelled = True
                raise
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if cancelled:
                    # shutting down: say so before the clean DISCONNECT
                    await self._publish_offline(client)
                self.connected = False
                if self._connected:
                    self._connected.set(0)
                self._client = None

    def _fail(self, text: str) -> None:
        # broker error texts are untrusted: printable only, short (they reach the web page)
        self.last_error = "".join(c if c.isprintable() else " " for c in text)[:200] or "error"

    async def run(self) -> None:
        backoff = BACKOFF_MIN
        while True:
            if self.config.mqtt is None:  # not configured (yet, or any more): idle until settings change
                self.last_error = None
                self._wake.clear()
                if self.config.mqtt is None:
                    await self._wake.wait()
                continue
            started = time.monotonic()
            try:
                await self._session()
                if self._reconnect.is_set():
                    backoff = BACKOFF_MIN
                    continue  # connection settings changed: connect again now
            except asyncio.CancelledError:
                raise
            except aiomqtt.MqttError as e:
                log.warning("mqtt connection lost: %s", e)
                self._fail(str(e))
            except ConfigError as e:
                log.error("mqtt configuration problem: %s", e)
                self._fail(str(e))
            except Exception as e:
                log.exception("mqtt bridge error")
                self._fail(type(e).__name__)
            if time.monotonic() - started > 30:
                backoff = BACKOFF_MIN
            try:  # back off, but new connection settings end the wait at once
                await asyncio.wait_for(self._reconnect.wait(), backoff)
                backoff = BACKOFF_MIN
                continue
            except asyncio.TimeoutError:
                pass
            backoff = min(BACKOFF_MAX, backoff * 2)
