"""Status page formats other than Atlassian's, for the ``statuspage`` source: instatus (``/summary.json``), Better
Stack (``/index.json``) and status.io (``https://api.status.io/1.0/status/<id>``).

Each converter turns the vendor's JSON into the shape of an Atlassian summary (``components``, ``incidents``,
``scheduled_maintenances``), so severity, filters and widgets work the same way. An incident may carry ``_state``
(``degraded | partial | major | maintenance``, a key of the plugin's severity mapping); ``_by_title`` says the format
has no component list, so the ``components`` filter matches titles. The input is untrusted.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugins._common import parse_iso

INSTATUS_PAGE = ("UP", "HASISSUES", "UNDERMAINTENANCE")
INSTATUS_IMPACT = {"DEGRADEDPERFORMANCE": "degraded", "MINOROUTAGE": "partial", "PARTIALOUTAGE": "partial",
                   "MAJOROUTAGE": "major", "UNDERMAINTENANCE": "maintenance"}
BETTERSTACK_STATE = {"operational": "operational", "degraded": "degraded_performance", "downtime": "major_outage",
                     "maintenance": "under_maintenance"}
BETTERSTACK_IMPACT = {"downtime": "major", "maintenance": "maintenance"}
STATUSIO_STATE = {100: "operational", 200: "under_maintenance", 300: "degraded_performance", 400: "partial_outage",
                  500: "major_outage", 600: "partial_outage"}  # 600: security event


def _dicts(value: Any) -> list[Mapping[str, Any]]:
    return [x for x in value if isinstance(x, Mapping)] if isinstance(value, list) else []


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _time(value: Any) -> float | None:
    dt = parse_iso(value)
    return dt.timestamp() if dt else None


def detect(body: Any) -> str | None:
    """``atlassian | instatus | betterstack | statusio``, or None for any other JSON."""
    if not isinstance(body, Mapping):
        return None
    if isinstance(body.get("components"), list):
        return "atlassian"
    if _map(body.get("page")).get("status") in INSTATUS_PAGE:
        return "instatus"
    if _map(body.get("data")).get("type") == "status_page" and isinstance(body.get("included"), list):
        return "betterstack"
    result = _map(body.get("result"))
    if isinstance(result.get("status"), list) and isinstance(result.get("status_overall"), Mapping):
        return "statusio"
    return None


def from_instatus(body: Mapping[str, Any], now: float) -> dict[str, Any]:
    incidents: list[dict[str, Any]] = []
    maintenances: list[dict[str, Any]] = []
    for i in _dicts(body.get("activeIncidents")):
        if i.get("status") == "RESOLVED":
            continue
        out: dict[str, Any] = {"name": str(i.get("name") or "incident"), "started_at": i.get("started")}
        if i.get("impact") == "OPERATIONAL":
            out["impact"] = "none"
        else:
            out["_state"] = INSTATUS_IMPACT.get(str(i.get("impact")), "degraded")
        incidents.append(out)
    for m in _dicts(body.get("activeMaintenances")):
        if m.get("status") == "COMPLETED":
            continue
        start = _time(m.get("start"))
        running = m.get("status") == "INPROGRESS" or (start is not None and start <= now)
        name = str(m.get("name") or "maintenance")
        maintenances.append({"id": str(m.get("id") or name), "name": name, "scheduled_for": m.get("start"),
                             "status": "in_progress" if running else "scheduled"})
    # the page says something is wrong but lists nothing: keep that visible
    status = _map(body.get("page")).get("status")
    if status == "HASISSUES" and not incidents:
        incidents.append({"name": "has issues", "_state": "degraded"})
    elif status == "UNDERMAINTENANCE" and not any(m["status"] == "in_progress" for m in maintenances):
        maintenances.append({"name": "maintenance", "status": "in_progress"})
    return {"components": [], "incidents": incidents, "scheduled_maintenances": maintenances, "_by_title": True}


def from_betterstack(body: Mapping[str, Any], now: float) -> dict[str, Any]:
    included = _dicts(body.get("included"))
    components: list[dict[str, Any]] = []
    for r in included:
        if r.get("type") != "status_page_resource":
            continue
        a = _map(r.get("attributes"))
        if a.get("status") == "not_monitored":
            continue
        components.append({"id": str(r.get("id")), "name": str(a.get("public_name") or "?"),
                           "status": BETTERSTACK_STATE.get(str(a.get("status")), "unknown")})
    by_id = {c["id"]: c for c in components}
    names = {c["id"]: c["name"] for c in components}
    incidents: list[dict[str, Any]] = []
    maintenances: list[dict[str, Any]] = []
    for r in included:
        if r.get("type") != "status_report":
            continue
        a = _map(r.get("attributes"))
        if a.get("aggregate_state") == "resolved":
            continue
        name = str(a.get("title") or "report")
        resources = _dicts(a.get("affected_resources"))
        ids = [str(x.get("status_page_resource_id")) for x in resources]
        affected = [{"id": i, "name": names[i]} for i in ids if i in names]
        if a.get("report_type") == "maintenance":
            start, end = _time(a.get("starts_at")), _time(a.get("ends_at"))
            if end is not None and end <= now:
                continue
            status = "scheduled" if start is not None and start > now else "in_progress"
            maintenances.append({"id": str(r.get("id") or name), "name": name, "status": status,
                                 "scheduled_for": a.get("starts_at"), "components": affected})
        else:
            for i, x in zip(ids, resources):
                # a report written by hand can say more than the monitor behind the resource, which may still be green
                state = BETTERSTACK_STATE.get(str(x.get("status")))
                if i in by_id and by_id[i]["status"] == "operational" and state:
                    by_id[i]["status"] = state
            incidents.append({"name": name, "started_at": a.get("starts_at"), "components": affected,
                              "_state": BETTERSTACK_IMPACT.get(str(a.get("aggregate_state")), "degraded")})
    return {"components": components, "incidents": incidents, "scheduled_maintenances": maintenances}


def from_statusio(body: Mapping[str, Any], now: float) -> dict[str, Any]:
    result = _map(body.get("result"))
    components: list[dict[str, Any]] = []
    for c in _dicts(result.get("status")):
        code = c.get("status_code")
        components.append({"id": str(c.get("id")), "name": str(c.get("name") or "?"),
                           "status": STATUSIO_STATE.get(code, "unknown") if isinstance(code, int) else "unknown",
                           "updated_at": c.get("updated")})
    names = {c["id"]: c["name"] for c in components}

    def affected(entry: Mapping[str, Any]) -> list[dict[str, str]]:
        refs = entry.get("components_affected")
        ids = [str(x.get("_id") or x.get("id")) if isinstance(x, Mapping) else str(x)
               for x in (refs if isinstance(refs, list) else [])]
        return [{"id": i, "name": names[i]} for i in ids if i in names]

    incidents = [{"name": str(i.get("name") or "incident"), "started_at": i.get("datetime_open"),
                  "components": affected(i), "_state": "degraded"} for i in _dicts(result.get("incidents"))]
    maintenances: list[dict[str, Any]] = []
    listed = _map(result.get("maintenance"))
    for key, status in (("active", "in_progress"), ("upcoming", "scheduled")):
        for m in _dicts(listed.get(key)):
            name = str(m.get("name") or "maintenance")
            maintenances.append({"id": str(m.get("_id") or name), "name": name, "status": status,
                                 "scheduled_for": m.get("datetime_planned_start"), "components": affected(m)})
    return {"components": components, "incidents": incidents, "scheduled_maintenances": maintenances,
            "status": {"description": str(_map(result.get("status_overall")).get("status") or "")}}


CONVERTERS = {"instatus": from_instatus, "betterstack": from_betterstack, "statusio": from_statusio}
