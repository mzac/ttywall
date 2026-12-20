"""Prometheus text exposition: a small parser and a GET helper for the sources that read an exporter's ``/metrics``
(``ceph``, ``zfs``). Read-only: one GET, the body is capped, nothing is evaluated.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context

MAX_BODY = 16 * 1024 * 1024
MAX_SAMPLES = 200_000

Sample = tuple[Mapping[str, str], float]


def _labels(text: str, i: int) -> tuple[dict[str, str], int]:
    """Parse ``{a="b",c="d"}`` starting after the ``{``; returns the labels and the index after ``}``."""
    out: dict[str, str] = {}
    n = len(text)
    while i < n:
        while i < n and text[i] in " ,":
            i += 1
        if i < n and text[i] == "}":
            return out, i + 1
        j = text.index("=", i)
        key = text[i:j].strip()
        if text[j + 1] != '"':
            raise ValueError("label value not quoted")
        k = j + 2
        buf: list[str] = []
        while text[k] != '"':
            c = text[k]
            if c == "\\":
                k += 1
                c = {"n": "\n"}.get(text[k], text[k])
            buf.append(c)
            k += 1
        out[key] = "".join(buf)
        i = k + 1
    raise ValueError("unterminated labels")


def parse(text: str) -> dict[str, list[Sample]]:
    """``{metric name: [(labels, value), ...]}``. Comments are skipped; NaN/Inf samples are dropped.
    Raises ValueError for a line that is not exposition text."""
    out: dict[str, list[Sample]] = {}
    count = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            br = line.find("{")
            sp = line.find(" ")
            if br != -1 and (sp == -1 or br < sp):
                name = line[:br]
                labels, end = _labels(line, br + 1)
                rest = line[end:].split()
            else:
                parts = line.split()
                name, labels, rest = parts[0], {}, parts[1:]
            value = float(rest[0])
        except (ValueError, IndexError):
            raise ValueError("not Prometheus text") from None
        if not name or not math.isfinite(value):
            continue
        count += 1
        if count > MAX_SAMPLES:
            raise ValueError("too many samples")
        out.setdefault(name, []).append((labels, value))
    return out


async def fetch(ctx: Context, what: str, *, url: str | None = None) -> dict[str, list[Sample]]:
    """GET ``url`` (default the configured ``url``) with the optional bearer ``token`` secret and parse it."""
    headers = {"Accept": "text/plain"}
    token = ctx.secret("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    target = url or str(ctx.config["url"])
    async with ctx.http().get(target, headers=headers) as r:
        if r.status in (401, 403):
            raise AuthError(f"{what} rejected the request (HTTP {r.status}); check the bearer token")
        if r.status != 200:
            raise ConnectionError(f"{what} answered HTTP {r.status}")
        raw = await r.content.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise ValueError(f"{what} answer too large")
    try:
        data = parse(raw.decode("utf-8", "replace"))
    except ValueError:
        raise ValueError(f"{what} did not answer Prometheus text; check the URL (it ends in /metrics)") from None
    return data


def first(data: Mapping[str, list[Sample]], name: str) -> float | None:
    s = data.get(name)
    return s[0][1] if s else None


def total(data: Mapping[str, list[Sample]], name: str) -> float | None:
    s = data.get(name)
    return sum(v for _, v in s) if s else None


def clean(v: Any, n: int = 40) -> str:
    """Untrusted label text: printable only, cut."""
    return "".join(c for c in str(v) if c.isprintable())[:n]
