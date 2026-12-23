"""advisories plugin: security advisories for the products you run (docs/plugins/advisories.md).

Read-only: only ``GET`` of the public CISA KEV JSON feed and of the GitHub global security advisories REST list
(``/advisories``, public; an optional token only raises the rate limit). Conditional requests (ETag /
If-Modified-Since) and a cache that survives restarts keep an hourly poll cheap.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, ProblemsWidget, draw_table, notice, read_capped

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
GITHUB_URL = "https://api.github.com"
SEVERITY_DEFAULTS = {"kev": "crit", "critical": "warn", "advisory": "info"}
SEVERITY_TITLES = {"kev": "Known exploited (CISA KEV)", "critical": "Critical advisory (GitHub)",
                   "advisory": "Other new advisory"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
GHSA_LEVELS = ["low", "medium", "high", "critical"]
ECOSYSTEMS = ("actions", "composer", "erlang", "go", "maven", "npm", "nuget", "other", "pip", "pub", "rubygems",
              "rust", "swift")
MAX_PRODUCTS = 50
MAX_PACKAGES = 20
MAX_ROWS = 200  # kept per feed
MAX_BYTES = 8 * 1024 * 1024
PAUSE = 0.5
PRODUCT_RE = re.compile(r"^[^\x00-\x1f]{2,60}$")
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@/+:-]{0,99}$")
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
KEV_FIELDS = ("cveID", "vendorProject", "product", "vulnerabilityName", "dateAdded", "knownRansomwareCampaignUse")


def clean(v: Any, n: int = 80) -> str:
    """Text from a feed is untrusted: printable characters only, bounded."""
    return "".join(c for c in str(v) if c.isprintable()).strip()[:n]


def parse_package(text: str) -> tuple[str, str]:
    """``ecosystem:package`` (``pip:django``, ``npm:lodash``, ``go:github.com/example/lib``)."""
    eco, _, name = str(text).strip().partition(":")
    eco, name = eco.strip().lower(), name.strip()
    if eco not in ECOSYSTEMS or not PACKAGE_RE.match(name):
        raise ValueError(f"bad package {text!r}: expected 'ecosystem:package' with an ecosystem of "
                         + ", ".join(ECOSYSTEMS))
    return eco, name


def _day(text: Any) -> date | None:
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def kev_match(row: Mapping[str, Any], needles: list[str]) -> bool:
    """A needle matches at the start of a word of ``vendorProject product`` (``ssh`` does not match ``OpenSSH``,
    ``forti`` matches ``FortiOS``), case-insensitive."""
    hay = f"{row.get('vendorProject', '')} {row.get('product', '')}".lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(n), hay) for n in needles)


def parse_products(values: Any) -> list[str]:
    needles = []
    for p in values or []:
        if not PRODUCT_RE.match(str(p)) or len(str(p).strip()) < 2:
            raise ValueError("a vendor/product is 2 to 60 printable characters")
        needles.append(str(p).strip().lower())
    return needles


class AdvisoriesPlugin(Plugin):
    api = 1
    name = "advisories"
    title = "Security advisories (CISA KEV, GitHub)"
    category = "security"
    summary = "New known-exploited vulnerabilities (CISA KEV) and GitHub security advisories for what you run."
    keywords = ("cve", "kev", "vulnerability", "security", "ghsa", "advisory", "cisa")
    default_interval = 3600.0
    secrets = {"token": "Optional GitHub token (no scopes needed): only raises the rate limit of the advisories list"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "products": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_PRODUCTS, "title": "Vendors / products",
                         "description": "One per line: a word of the vendor or product name as in the CISA KEV catalog "
                                        "(fortinet, exchange, openssh), matched case-insensitively",
                         "x-ttywall": {"order": 1}},
            "packages": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_PACKAGES, "title": "Packages",
                         "description": "One per line: 'ecosystem:package' (pip:django, npm:lodash, go:github.com/example/lib) "
                                        "for GitHub security advisories; ecosystems: " + ", ".join(ECOSYSTEMS),
                         "x-ttywall": {"order": 2}},
            "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 14, "title": "Show new for",
                     "description": "An advisory is shown for this long after it was added to KEV or published",
                     "x-ttywall": {"order": 3, "unit": "days"}},
            "min_severity": {"enum": GHSA_LEVELS, "default": "high", "title": "Lowest GitHub severity",
                             "description": "GitHub advisories below this level are left out",
                             "x-ttywall": {"order": 4}},
            "kev": {"type": "boolean", "default": True, "title": "CISA KEV catalog",
                    "description": "Watch the CISA catalog of known exploited vulnerabilities (needs vendors / products)",
                    "x-ttywall": {"order": 5}},
            "kev_url": {"type": "string", "format": "uri", "default": KEV_URL, "title": "KEV feed URL",
                        "description": "Change it only for a mirror or a test server",
                        "x-ttywall": {"order": 6, "advanced": True}},
            "github_url": {"type": "string", "format": "uri", "default": GITHUB_URL, "title": "GitHub API URL",
                           "description": "Change it only for GitHub Enterprise or a test server",
                           "x-ttywall": {"order": 7, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each kind of advisory means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        try:
            needles = parse_products(options.get("products"))
        except ValueError:
            return ["products"], "bad-product"
        for i, p in enumerate(options.get("packages") or []):
            try:
                parse_package(p)
            except ValueError:
                return ["packages", i], "ecosystem:package"
        if not ((options.get("kev", True) and needles) or options.get("packages")):
            return ["products"], "nothing-to-watch"
        return None

    def __init__(self, now: Callable[[], float] = time.time, pause: float = PAUSE) -> None:
        self._now = now
        self._pause = pause
        self._cache: dict[str, dict[str, Any]] = {}  # "kev:<sig>" / "ghsa:<eco>:<name>" -> {etag, lm, rows}
        self._loaded = False
        self._dirty = False

    # ---- cache -------------------------------------------------------------------------------------------------
    def _load(self, ctx: Context) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            saved = ctx.load_state()
        except Exception:
            return
        feeds = saved.get("feeds") if isinstance(saved, dict) else None
        for k, e in (feeds.items() if isinstance(feeds, dict) else ()):
            if isinstance(k, str) and isinstance(e, dict) and isinstance(e.get("rows"), list) and all(
                    isinstance(r, dict) for r in e["rows"]):
                self._cache[k] = {"etag": str(e.get("etag") or ""), "lm": str(e.get("lm") or ""), "rows": e["rows"]}

    def _save(self, ctx: Context) -> None:
        if self._dirty:
            self._dirty = False
            ctx.save_state({"feeds": self._cache})

    async def _fetch(self, ctx: Context, key: str, url: str, headers: dict[str, str],
                     extract: Callable[[Any], list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], bool]:
        """Rows of one feed and whether they came from the cache after a failed fetch. Conditional GET."""
        hit = self._cache.get(key)
        h = {"Accept": "application/json", "User-Agent": USER_AGENT, **headers}
        if hit and hit["etag"]:
            h["If-None-Match"] = hit["etag"]
        if hit and hit["lm"]:
            h["If-Modified-Since"] = hit["lm"]
        try:
            async with ctx.http().get(url, headers=h) as r:
                if r.status == 304 and hit:
                    return hit["rows"], False
                host = url.split("?")[0].split("/")[2] if url.count("/") >= 2 else "the feed"
                if r.status == 401:
                    raise AuthError(f"{host} rejected the credentials (HTTP 401)")
                if r.status in (403, 429):
                    raise ConnectionError(f"rate limited or refused (HTTP {r.status}) by {host}")
                if r.status != 200:
                    raise ConnectionError(f"HTTP {r.status} from {host}")
                raw = await read_capped(r, MAX_BYTES, "the advisory feed")
                etag, lm = r.headers.get("ETag", ""), r.headers.get("Last-Modified", "")
            rows = extract(json.loads(raw))[:MAX_ROWS]
        except AuthError:
            raise
        except Exception as e:
            if hit:
                return hit["rows"], True
            if isinstance(e, (ValueError, KeyError, TypeError, AttributeError)):
                raise ValueError("unexpected answer from the advisory feed") from None
            raise
        self._cache[key] = {"etag": clean(etag, 200), "lm": clean(lm, 100), "rows": rows}
        self._dirty = True
        return rows, False

    # ---- feeds -------------------------------------------------------------------------------------------------
    @staticmethod
    def _kev_rows(needles: list[str]) -> Callable[[Any], list[dict[str, Any]]]:
        def extract(body: Any) -> list[dict[str, Any]]:
            vulns = body["vulnerabilities"]
            if not isinstance(vulns, list):
                raise ValueError("vulnerabilities")
            out = []
            for v in vulns:
                if isinstance(v, dict) and kev_match(v, needles):
                    out.append({k: clean(v.get(k, ""), 120) for k in KEV_FIELDS})
            out.sort(key=lambda r: r["dateAdded"], reverse=True)
            return out
        return extract

    @staticmethod
    def _ghsa_rows(body: Any) -> list[dict[str, Any]]:
        if not isinstance(body, list):
            raise ValueError("list expected")
        out = []
        for a in body:
            if not isinstance(a, dict) or a.get("withdrawn_at"):
                continue
            cvss = a.get("cvss") if isinstance(a.get("cvss"), dict) else {}
            score = cvss.get("score")
            out.append({"id": clean(a["ghsa_id"], 30), "cve": clean(a.get("cve_id") or "", 30),
                        "summary": clean(a.get("summary", ""), 120), "severity": clean(a.get("severity", ""), 10).lower(),
                        "score": float(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None,
                        "published": clean(a.get("published_at", ""), 25)})
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        days = int(cfg.get("days") or 14)
        floor = GHSA_LEVELS.index(cfg.get("min_severity") or "high")
        use_kev = cfg.get("kev", True)
        needles = parse_products(cfg.get("products"))
        packages = [parse_package(p) for p in cfg.get("packages") or []]
        if not ((use_kev and needles) or packages):
            raise ValueError("nothing to watch: list vendors/products (with the KEV catalog on) or packages")
        self._load(ctx)
        today = datetime.fromtimestamp(self._now(), timezone.utc).date()
        items: dict[str, Item] = {}
        stale = errors = sources = 0
        first: Exception | None = None

        if not (use_kev and needles):
            for k in [k for k in self._cache if k.startswith("kev:")]:
                del self._cache[k]  # KEV switched off or no vendors left
                self._dirty = True
        else:
            sources += 1
            sig = hashlib.sha256("\n".join(sorted(needles)).encode()).hexdigest()[:16]
            key = f"kev:{sig}"
            for k in [k for k in self._cache if k.startswith("kev:") and k != key]:
                del self._cache[k]  # the list changed: the old filtered rows are not valid
                self._dirty = True
            try:
                rows, was = await self._fetch(ctx, key, str(cfg.get("kev_url") or KEV_URL).strip(), {}, self._kev_rows(needles))
                stale += was
                for r in rows:
                    added = _day(r.get("dateAdded"))
                    if not r.get("cveID") or added is None or not 0 <= (today - added).days <= days:
                        continue
                    ransom = str(r.get("knownRansomwareCampaignUse", "")).lower() == "known"
                    prod = clean(f"{r.get('vendorProject', '')} {r.get('product', '')}", 40)
                    items[f"kev/{r['cveID']}"] = Item(
                        f"kev/{r['cveID']}", r["cveID"], Severity.parse(sev["kev"]),
                        f"known exploited: {r.get('vulnerabilityName') or prod}" + (" (ransomware)" if ransom else ""),
                        labels={"kind": "kev", "id": r["cveID"], "cve": r["cveID"], "product": prod, "kev": "yes",
                                "score": "", "published": added.isoformat(), "level": ""})
            except Exception as e:
                errors += 1
                first = first or e

        gh_keys = set()
        for n, (eco, name) in enumerate(packages):
            sources += 1
            key = f"ghsa:{eco}:{name}"
            gh_keys.add(key)
            if n and self._pause:
                await asyncio.sleep(self._pause)
            url = (str(cfg.get("github_url") or GITHUB_URL).strip().rstrip("/") + "/advisories?type=reviewed"
                   f"&ecosystem={quote(eco)}&affects={quote(name, safe='')}&per_page=50&sort=published&direction=desc")
            hdr = {"X-GitHub-Api-Version": "2022-11-28"}
            token = ctx.secret("token")
            if token:
                hdr["Authorization"] = f"Bearer {token}"
            try:
                rows, was = await self._fetch(ctx, key, url, hdr, self._ghsa_rows)
                stale += was
                for r in rows:
                    pub = _day(r.get("published"))
                    level = r.get("severity") if r.get("severity") in GHSA_LEVELS else ""
                    if pub is None or not 0 <= (today - pub).days <= days or not r.get("id"):
                        continue
                    if level and GHSA_LEVELS.index(level) < floor:
                        continue
                    cve = r.get("cve") or ""
                    if f"kev/{cve}" in items:  # the KEV row already says it, and says it stronger
                        continue
                    crit = level == "critical" or (isinstance(r.get("score"), float) and r["score"] >= 9.0)
                    sv = Severity.parse(sev["critical"] if crit else sev["advisory"])
                    score = f"{r['score']:.1f}" if isinstance(r.get("score"), float) else ""
                    items[f"ghsa/{r['id']}"] = Item(
                        f"ghsa/{r['id']}", cve or r["id"], sv,
                        (r.get("summary") or "advisory") + f" ({name})",
                        labels={"kind": "ghsa", "id": r["id"], "cve": cve, "product": name, "kev": "",
                                "score": score, "published": pub.isoformat(), "level": level})
            except AuthError:
                raise
            except Exception as e:
                errors += 1
                first = first or e
        for k in [k for k in self._cache if k.startswith("ghsa:") and k not in gh_keys]:
            del self._cache[k]  # package removed from the list
            self._dirty = True
        self._save(ctx)
        if errors and errors == sources:
            assert first is not None
            raise first
        rows_ = list(items.values())
        return Snapshot(items=tuple(rows_), facts={
            "advisories": len(rows_), "kev": sum(1 for i in rows_ if i.labels["kind"] == "kev"),
            "stale": stale, "failed_feeds": errors})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; {snap.facts['advisories']} advisories in the last {int(ctx.config.get('days') or 14)} days"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (
    Column("ID", 13, 10),
    Column("PRODUCT", 7, 9),
    Column("SCORE", 5, 5, "r"),
    Column("KEV", 3, 7),
    Column("PUBLISHED", 10, 4),
)


class ListWidget:
    """CVE, product, score, KEV flag and date, known-exploited first, then by severity, then newest. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 5), (70, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.items:
            notice(canvas, view, "no new advisories")
            return
        order = sorted(view.items, key=lambda i: (i.labels.get("kev") != "yes", -int(i.severity), [-ord(c) for c in i.labels.get("published", "")], i.title))
        rows = []
        for it in order:
            fg = SEV_FG.get(it.severity, C_GREY)
            lb = it.labels
            rows.append((Cell(lb.get("cve") or lb.get("id") or it.title, fg, it.severity >= Severity.WARN),
                         Cell(lb.get("product", ""), C_WHITE), Cell(lb.get("score") or lb.get("level") or "-", C_GREY),
                         Cell("KEV" if lb.get("kev") else "-", fg if lb.get("kev") else C_DIM),
                         Cell(lb.get("published", "-"), C_GREY)))
        draw_table(canvas, COLUMNS, rows[: self.max] if self.max else rows)


AdvisoriesPlugin.widgets = {"list": ListWidget, "problems": ProblemsWidget}
