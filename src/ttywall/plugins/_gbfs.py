"""Reading GBFS 2.x and 3.x files (the General Bikeshare Feed Specification, https://gbfs.org) for the ``bikeshare``
plugin. Pure parsing, no I/O. Everything in a feed is untrusted: text is cleaned and cut, numbers are checked."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping
from urllib.parse import urlsplit

from ttywall.plugins._common import sanitize

ELECTRIC = ("electric_assist", "electric")
LICENCE_URLS = {"creativecommons.org/publicdomain/zero/1.0": "CC0-1.0", "creativecommons.org/licenses/by/4.0": "CC-BY-4.0",
                "creativecommons.org/licenses/by-sa/4.0": "CC-BY-SA-4.0",
                "opendatacommons.org/licenses/odbl/1-0": "ODbL-1.0", "opendatacommons.org/licenses/by/1-0": "ODC-By-1.0"}
TERMS = "operator's terms apply"


def text(value: Any, language: str = "", limit: int = 60) -> str:
    """A string (2.x) or a list of ``{text, language}`` (3.x), in ``language`` else English else the first."""
    if isinstance(value, list):
        rows = [r for r in value if isinstance(r, Mapping) and isinstance(r.get("text"), str)]
        for want in (language, "en"):
            hit = next((r for r in rows if want and str(r.get("language", "")).lower().split("-")[0] == want.split("-")[0]),
                       None)
            if hit:
                value = hit["text"]
                break
        else:
            value = rows[0]["text"] if rows else ""
    if not isinstance(value, str):
        return ""
    return " ".join(sanitize(value[:1000]).split())[:limit]


def ident(value: Any) -> str:
    """A station or vehicle type id: a string by the specification, a number in some feeds."""
    return str(value)[:128] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 10_000 else None


def flag(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    return bool(value) if value in (0, 1) else default


def stamp(value: Any) -> int | None:
    """Epoch seconds: POSIX time (2.x) or RFC 3339 (3.x)."""
    if type(value) in (int, float):
        return int(value) if 1_000_000_000 < value < 2 ** 36 else None
    if isinstance(value, str):
        try:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return int(d.timestamp()) if d.tzinfo else None
    return None


def ttl(doc: Mapping[str, Any]) -> int:
    v = doc.get("ttl")
    return int(v) if type(v) in (int, float) and 0 <= v <= 10 ** 9 else 0


def data_of(doc: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(doc, Mapping) or not isinstance(doc.get("data"), Mapping):
        raise ValueError(f"{what}: not a GBFS file")
    return doc["data"]


def web_url(value: Any) -> str:
    """The value when it is a usable web address, else ""; never raises."""
    if not isinstance(value, str) or len(value) > 500:
        return ""
    try:
        parts = urlsplit(value)
        parts.port                          # noqa: B018 - raises when it is not a port
    except ValueError:
        return ""
    return value if parts.scheme in ("http", "https") and parts.hostname else ""


def origin(url: str) -> tuple[str, str, int]:
    p = urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or (443 if p.scheme == "https" else 80)


def feeds(doc: Any, language: str = "") -> dict[str, str]:
    """``{file name: url}`` of the discovery file ``gbfs.json``."""
    data = data_of(doc, "gbfs.json")
    rows = data.get("feeds")
    if not isinstance(rows, list):                     # 2.x: one list per language
        langs = [k for k, v in data.items() if isinstance(v, Mapping) and isinstance(v.get("feeds"), list)]
        if not langs:
            raise ValueError("gbfs.json: no list of feeds")
        pick = next((k for want in (language, "en") for k in langs
                     if want and k.lower().split("-")[0] == want.split("-")[0]), langs[0])
        rows = data[pick]["feeds"]
    out: dict[str, str] = {}
    for r in rows[:100]:
        if isinstance(r, Mapping) and isinstance(r.get("name"), str) and web_url(r.get("url")):
            out[r["name"]] = r["url"]
    for need in ("station_information", "station_status"):
        if need not in out:
            raise ValueError(f"gbfs.json lists no {need}: free-floating systems are not supported")
    return out


def stations_of(doc: Any, what: str) -> list[Mapping[str, Any]]:
    rows = data_of(doc, what).get("stations")
    if not isinstance(rows, list):
        raise ValueError(f"{what}: no list of stations")
    return [r for r in rows if isinstance(r, Mapping) and ident(r.get("station_id"))]


def information(doc: Any, language: str = "") -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in stations_of(doc, "station_information"):
        lat, lon = r.get("lat"), r.get("lon")
        where = (float(lat), float(lon)) if type(lat) in (int, float) and type(lon) in (int, float) \
            and -90 <= lat <= 90 and -180 <= lon <= 180 else None
        out[ident(r["station_id"])] = {"name": text(r.get("name"), language), "at": where}
    return out


def electric_types(doc: Any) -> frozenset[str]:
    rows = data_of(doc, "vehicle_types").get("vehicle_types")
    if not isinstance(rows, list):
        raise ValueError("vehicle_types: no list of types")
    return frozenset(ident(r.get("vehicle_type_id")) for r in rows
                     if isinstance(r, Mapping) and r.get("propulsion_type") in ELECTRIC)


def status(row: Mapping[str, Any], electric: frozenset[str] | None) -> dict[str, Any]:
    """One station of ``station_status``: 3.x says vehicles, 2.x says bikes. A value the feed does not give is None,
    never 0."""
    def first(*names: str) -> int | None:
        return next((v for v in (count(row.get(n)) for n in names) if v is not None), None)

    bikes = first("num_vehicles_available", "num_bikes_available")
    ebikes = None
    kinds = row.get("vehicle_types_available")
    if electric is not None and isinstance(kinds, list):
        ebikes = sum(count(k.get("count")) or 0 for k in kinds
                     if isinstance(k, Mapping) and ident(k.get("vehicle_type_id")) in electric)
    else:
        ebikes = count(row.get("num_ebikes_available"))       # not in the specification, but common in 2.x
    if ebikes is not None:
        ebikes = min(ebikes, bikes) if bikes is not None else None
    broken = (first("num_vehicles_disabled", "num_bikes_disabled") or 0) + (count(row.get("num_docks_disabled")) or 0)
    installed = flag(row.get("is_installed"))
    return {"bikes": bikes, "ebikes": ebikes, "docks": count(row.get("num_docks_available")), "broken": broken,
            "installed": installed, "renting": flag(row.get("is_renting")), "returning": flag(row.get("is_returning")),
            "reported": stamp(row.get("last_reported"))}


def credit(doc: Any, language: str = "") -> dict[str, Any]:
    """From ``system_information``: who to name, the licence and the link to the terms. A feed that states neither
    ``license_id`` nor ``license_url`` is CC0 by the specification."""
    d = data_of(doc, "system_information")
    name = text(d.get("name"), language, 40)
    asked = text(d.get("attribution_organization_name"), language, 80)
    who = asked or text(d.get("operator"), language, 80) or name
    lid = text(d.get("license_id"), language, 40)
    url = web_url(d.get("license_url"))
    licence = lid
    if not licence and url:
        p = urlsplit(url)
        bare = (p.hostname or "").removeprefix("www.") + p.path.rstrip("/").removesuffix("/legalcode")
        licence = LICENCE_URLS.get(bare, TERMS)
    if not licence:                           # a link that cannot be read is still a licence of the operator's own
        licence = TERMS if d.get("license_url") else "CC0-1.0"
    return {"system": name, "credit": who, "licence": licence, "licence_url": url if licence == TERMS else "",
            "credit_required": bool(asked) or not licence.upper().startswith("CC0")}
