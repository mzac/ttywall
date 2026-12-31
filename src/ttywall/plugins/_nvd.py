"""NVD CVE API 2.0 for the advisories plugin (docs/plugins/advisories.md).

Read-only: ``GET`` of one fixed URL, one query per product (``virtualMatchString``), published within the source's
window. Which versions are affected is decided here from the CVE's CPE match criteria, so a version that changes
needs no new request, and a version that cannot be compared gives "cannot tell" (``None``), never yes or no.

This product uses the NVD API but is not endorsed or certified by the NVD.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from aiohttp import ClientTimeout
from yarl import URL

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._common import read_capped

NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
NOTICE = "This product uses the NVD API but is not endorsed or certified by the NVD."
MAX_DAYS = 120  # the longest date range the API accepts
CACHE_SECONDS = 2 * 3600.0  # one query at most this often
PER_PAGE = 500
MAX_PAGES = 4
MAX_ROWS = 100  # newest CVEs kept per query
MAX_MATCHES = 30  # CPE match entries of the product kept per CVE
MAX_BYTES = 20 * 1024 * 1024
REQUEST_TIMEOUT = 60.0  # a page of 500 CVEs can take NVD longer than the usual 10 seconds
LEVELS = ("low", "medium", "high", "critical")
# the public limits are 5 requests (50 with a key) in a rolling 30 seconds
PAUSE_PUBLIC = 6.5
PAUSE_KEY = 1.0
BACKOFF_FIRST = 600.0
BACKOFF_MAX = 6 * 3600.0

_NAME = r"[a-z0-9][a-z0-9._-]{0,63}"
_NAME_RE = re.compile(rf"^{_NAME}$")
_REF_RE = re.compile(r"^[A-Za-z0-9_-]+\.[^\s]{1,120}$")  # <source id>.<fact key>
_VERSION_RE = re.compile(r"^[vV]?(\d{1,12}(?:\.\d{1,12}){0,7})(.*)$")
_CVE_RE = re.compile(r"^CVE-\d{4}-\d{4,19}$")


@dataclass(frozen=True)
class Entry:
    """One line of the ``cpes`` option."""

    part: str
    vendor: str
    product: str
    version: str = ""  # literal version
    ref: tuple[str, str] | None = None  # (source id, fact key)

    @property
    def criteria(self) -> str:
        return f"cpe:2.3:{self.part}:{self.vendor}:{self.product}"


def parse_cpe(text: str) -> Entry:
    """``vendor:product``, ``vendor:product:version`` or ``vendor:product:fact:<source id>.<fact key>``; the long form
    ``cpe:2.3:<a|o|h>:vendor:product...`` names an operating system or hardware."""
    bad = ValueError(f"bad entry {str(text)[:80]!r}: expected 'vendor:product', 'vendor:product:version' or "
                     "'vendor:product:fact:<source id>.<fact key>', optionally starting 'cpe:2.3:o:'")
    s, part = str(text).strip(), "a"
    if s.lower().startswith("cpe:"):
        head = s.split(":", 3)
        if len(head) != 4 or head[1] != "2.3" or head[2].lower() not in ("a", "o", "h"):
            raise bad
        part, s = head[2].lower(), head[3]
    vendor, _, rest = s.partition(":")
    product, _, rest = rest.partition(":")
    vendor, product, rest = vendor.strip().lower(), product.strip().lower(), rest.strip()
    if not _NAME_RE.match(vendor) or not _NAME_RE.match(product):
        raise bad
    if rest.lower().startswith("fact:"):
        ref = rest[5:].strip()
        if not _REF_RE.match(ref):
            raise bad
        source, _, key = ref.partition(".")
        return Entry(part, vendor, product, ref=(source, key))
    while rest == "*" or rest.endswith(":*"):  # a pasted full CPE name
        rest = rest[:-1].rstrip(":")
    if rest and (len(rest) > 40 or split_version(rest) is None):
        raise bad
    return Entry(part, vendor, product, version=rest)


def split_version(text: str) -> tuple[tuple[int, ...], str] | None:
    """(numbers without trailing zeros, suffix) of a version, or None. Build metadata (``+k3s1``) is ignored."""
    m = _VERSION_RE.match(str(text).strip())
    if not m:
        return None
    suffix = m.group(2)
    if suffix.startswith("+"):
        suffix = ""
    if suffix.startswith(".") or suffix[:1].isdigit():
        return None
    nums = [int(x) for x in m.group(1).split(".")]
    while len(nums) > 1 and not nums[-1]:
        nums.pop()
    return tuple(nums), suffix.strip().lower()


def compare(version: str, bound: str) -> int | None:
    """-1, 0 or 1; None when it cannot be told (not a version, or equal numbers with different suffixes, as in
    ``2.0.0-rc1`` against ``2.0.0``: pre-release, patch level and distribution revision cannot be ordered)."""
    a, b = split_version(version), split_version(bound)
    if a is None or b is None:
        return None
    if a[0] != b[0]:
        return -1 if a[0] < b[0] else 1
    return 0 if a[1] == b[1] else None


def _match(version: str, m: list[str]) -> bool | None:
    """Whether ``version`` is inside one CPE match ``[version, update, startIncl, startExcl, endIncl, endExcl]``."""
    exact, update, start_in, start_ex, end_in, end_ex = m
    if exact == "-":
        return None
    if exact != "*":
        c = compare(version, exact)
        if c is None:
            return None
        if c:
            return False
        return True if update in ("*", "-", "") else None  # one patch level or release candidate of this version
    unsure = False
    for bound, outside in ((start_in, (-1,)), (start_ex, (-1, 0)), (end_in, (1,)), (end_ex, (0, 1))):
        if not bound:
            continue
        c = compare(version, bound)
        if c is None:
            unsure = True
        elif c in outside:
            return False
    return None if unsure else True


def affected(version: str, row: dict[str, Any]) -> bool | None:
    """Is the product (at ``version``; "" = whatever version) affected by this CVE? None = cannot tell."""
    matches = row.get("m") or []
    if not version:
        return True if matches else None if row.get("u") else False
    found = [_match(version, m) for m in matches]
    if True in found:
        return True
    return None if None in found or row.get("u") else False


def _clean(v: Any, n: int) -> str:
    return "".join(c for c in str(v) if c.isprintable()).strip()[:n]


def _score(metrics: Any) -> tuple[float | None, str]:
    metrics = metrics if isinstance(metrics, dict) else {}
    for key in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
        rows = [r for r in metrics.get(key) or [] if isinstance(r, dict) and isinstance(r.get("cvssData"), dict)]
        if not rows:
            continue
        r = next((r for r in rows if r.get("type") == "Primary"), rows[0])
        score = r["cvssData"].get("baseScore")
        level = str(r["cvssData"].get("baseSeverity") or r.get("baseSeverity") or "").lower()
        return (float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None,
                level if level in LEVELS else "")
    return None, ""


def _cve_row(cve: dict[str, Any], want: tuple[str, str, str]) -> dict[str, Any] | None:
    cid = str(cve.get("id", ""))
    if not _CVE_RE.match(cid) or cve.get("vulnStatus") == "Rejected":
        return None
    matches: list[list[str]] = []
    unsure = not cve.get("configurations")  # not analysed (yet)
    for conf in cve.get("configurations") or []:
        for node in conf.get("nodes") or []:
            for cm in node.get("cpeMatch") or []:
                f = [x.replace("\\", "") for x in re.split(r"(?<!\\):", str(cm.get("criteria", "")))]
                if len(f) < 7 or (f[2], f[3].lower(), f[4].lower()) != want or cm.get("vulnerable") is not True:
                    continue
                if node.get("negate") or conf.get("negate") or len(matches) >= MAX_MATCHES:
                    unsure = True
                    continue
                m = [_clean(f[5], 40), _clean(f[6], 20)] + [
                    _clean(cm.get(k) or "", 40) for k in
                    ("versionStartIncluding", "versionStartExcluding", "versionEndIncluding", "versionEndExcluding")]
                if m not in matches:
                    matches.append(m)
    if not matches and not unsure:
        return None  # the product is only the platform of another product's flaw
    english = next((d.get("value", "") for d in cve.get("descriptions") or [] if d.get("lang") == "en"), "")
    score, level = _score(cve.get("metrics"))
    return {"id": cid, "summary": _clean(english, 100), "score": score, "level": level,
            "published": _clean(cve.get("published", ""), 25), "kev": bool(cve.get("cisaExploitAdd")),
            "m": matches, "u": unsure}


def _iso(t: datetime) -> str:
    return quote(t.strftime("%Y-%m-%dT%H:%M:%S.000+00:00"), safe=":")


class Waiting(ConnectionError):
    """NVD refused or was busy: no request before the back-off is over."""


class NvdClient:
    """Queries, their cache and the back-off of one source. ``data``/``load`` are what survives a restart."""

    _next_slot = 0.0  # shared by every source in the process: the limit counts per address

    def __init__(self, url: str = NVD_URL, pause: float | None = None) -> None:
        self.url = url
        self.pause = pause  # None: by whether there is a key
        self.cache: dict[str, dict[str, Any]] = {}  # "<days>:<lowest level>:<criteria>" -> {at, rows, cut}
        self.until = 0.0
        self.strikes = 0
        self.dirty = False

    # ---- state -------------------------------------------------------------------------------------------------
    def load(self, saved: Any, now: float) -> None:
        if not isinstance(saved, dict):
            return
        until, strikes = saved.get("until"), saved.get("strikes")
        if isinstance(until, (int, float)) and until <= now + BACKOFF_MAX:
            self.until = float(until)
        if isinstance(strikes, int):
            self.strikes = max(0, min(strikes, 20))
        queries = saved.get("queries")
        for k, e in (queries.items() if isinstance(queries, dict) else ()):
            if (isinstance(e, dict) and isinstance(e.get("at"), (int, float)) and e["at"] <= now + 60
                    and isinstance(e.get("rows"), list)
                    and all(isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("m"), list)
                            and all(isinstance(m, list) and len(m) == 6 for m in r["m"]) for r in e["rows"])):
                self.cache[k] = {"at": float(e["at"]), "rows": e["rows"], "cut": bool(e.get("cut"))}

    def data(self, room: int) -> dict[str, Any]:
        """What to save, newest queries first, within ``room`` bytes (a query left out is asked again after a restart)."""
        queries: dict[str, Any] = {}
        used = 100
        for k, e in sorted(self.cache.items(), key=lambda kv: -kv[1]["at"]):
            size = len(json.dumps(e)) + len(k) + 8
            if used + size <= room:
                queries[k] = e
                used += size
        return {"until": self.until, "strikes": self.strikes, "queries": queries}

    def keep(self, keys: set[str]) -> None:
        for k in [k for k in self.cache if k not in keys]:
            del self.cache[k]
            self.dirty = True

    # ---- requests ----------------------------------------------------------------------------------------------
    @staticmethod
    def key(entry: Entry, days: int, floor: int = 0) -> str:
        return f"{min(days, MAX_DAYS)}:{floor}:{entry.criteria}"

    def fresh(self, entry: Entry, days: int, now: float, floor: int = 0) -> bool:
        hit = self.cache.get(self.key(entry, days, floor))
        return bool(hit) and 0 <= now - hit["at"] < CACHE_SECONDS

    async def query(self, ctx: Context, entry: Entry, days: int, now: float,
                    floor: int = 0) -> tuple[list[dict[str, Any]], bool, bool]:
        """(rows, incomplete, stale) for one product; the cache when it is recent or NVD cannot be asked. CVEs below
        ``LEVELS[floor]`` are left out before the newest ``MAX_ROWS`` are kept, unless known to be exploited."""
        key = self.key(entry, days, floor)
        hit = self.cache.get(key)
        if hit and self.fresh(entry, days, now, floor):
            return hit["rows"], hit["cut"], False
        try:
            rows, cut = await self._fetch(ctx, entry, min(days, MAX_DAYS), now, floor)
        except AuthError:
            raise
        except Exception as e:
            if hit:
                return hit["rows"], hit["cut"], True
            if isinstance(e, (ValueError, KeyError, TypeError, AttributeError)):
                raise ValueError("unexpected answer from NVD") from None
            raise
        self.cache[key] = {"at": now, "rows": rows, "cut": cut}
        self.dirty = True
        return rows, cut, False

    async def _fetch(self, ctx: Context, entry: Entry, days: int, now: float,
                     floor: int) -> tuple[list[dict[str, Any]], bool]:
        if now < self.until:
            raise Waiting(f"waiting {int(self.until - now)} s before the next request to NVD")
        end = datetime.fromtimestamp(now, timezone.utc)
        first = end - timedelta(days=min(days + 1, MAX_DAYS))  # + 1: the whole of the oldest day, when it fits
        base = (f"{self.url}?virtualMatchString={quote(entry.criteria, safe=':')}&noRejected"
                f"&pubStartDate={_iso(first)}&pubEndDate={_iso(end)}"
                f"&resultsPerPage={PER_PAGE}")
        api_key = ctx.secret("nvd_api_key")
        headers = {"Accept": "application/json", "User-Agent": "ttywall (+https://github.com/mzac/ttywall)"}
        if api_key:
            headers["apiKey"] = api_key
        pause = self.pause if self.pause is not None else PAUSE_KEY if api_key else PAUSE_PUBLIC
        want = (entry.part, entry.vendor, entry.product)
        rows: list[dict[str, Any]] = []
        start = 0
        for _ in range(MAX_PAGES):
            slot = max(time.monotonic(), NvdClient._next_slot if pause else 0.0)
            NvdClient._next_slot = slot + pause
            await asyncio.sleep(max(0.0, slot - time.monotonic()))
            # redirects are not followed: the key goes to this host only
            async with ctx.http().get(URL(f"{base}&startIndex={start}", encoded=True), headers=headers,
                                      allow_redirects=False, timeout=ClientTimeout(total=REQUEST_TIMEOUT)) as r:
                message = r.headers.get("message", "")
                if r.status != 200 and "apikey" in message.replace(" ", "").lower():
                    raise AuthError("NVD rejected the API key")
                if r.status in (403, 429, 503):
                    try:
                        asked = float(int(r.headers.get("Retry-After", "")))
                    except ValueError:
                        asked = 0.0
                    wait = min(BACKOFF_MAX, max(asked, BACKOFF_FIRST * 2 ** min(self.strikes, 10)))
                    self.strikes += 1
                    self.until = now + wait
                    self.dirty = True
                    raise Waiting(f"NVD answered HTTP {r.status}: no further request for {int(wait)} s")
                if r.status != 200:
                    raise ConnectionError(f"HTTP {r.status} from NVD" + (f": {_clean(message, 80)}" if message else ""))
                body = json.loads(await read_capped(r, MAX_BYTES, "the NVD answer"))
            total, got = int(body["totalResults"]), body["vulnerabilities"]
            if not isinstance(got, list):
                raise ValueError("vulnerabilities")
            rows += [row for row in (_cve_row(v["cve"], want) for v in got)
                     if row and (row["kev"] or not row["level"] or LEVELS.index(row["level"]) >= floor)]
            start += len(got)
            if start >= total or not got:
                break
        if self.strikes:
            self.strikes, self.until, self.dirty = 0, 0.0, True
        rows.sort(key=lambda r: r["published"], reverse=True)
        return rows[:MAX_ROWS], start < total or len(rows) > MAX_ROWS
