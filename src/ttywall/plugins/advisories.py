"""advisories plugin: security advisories for the products you run (docs/plugins/advisories.md).

Read-only: only ``GET`` of the public CISA KEV JSON feed, of the GitHub global security advisories REST list
(``/advisories``, public; an optional token only raises the rate limit) and of the NVD CVE API 2.0 (``py``).
Conditional requests (ETag / If-Modified-Since) and a cache that survives restarts keep an hourly poll cheap.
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
from ttywall.plugins._nvd import NOTICE, NVD_URL, Entry, NvdClient, affected, parse_cpe, split_version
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
MAX_CPES = 10
STATE_BUDGET = 62_000  # ctx.save_state takes 64 KiB; NVD results get what the other feeds leave
TEST_NVD_QUERIES = 2  # a connection test has 20 seconds and NVD wants pauses between requests
PENDING_STEP = 60.0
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
    title = "Security advisories (CISA KEV, GitHub, NVD)"
    category = "security"
    summary = "New known-exploited vulnerabilities (CISA KEV), GitHub advisories and NVD CVEs for what you run."
    keywords = ("cve", "kev", "vulnerability", "security", "ghsa", "advisory", "cisa", "nvd", "cvss", "cpe")
    default_interval = 3600.0
    secrets = {"token": "Optional GitHub token (no scopes needed): only raises the rate limit of the advisories list",
               "nvd_api_key": "Optional NVD API key: raises the NVD rate limit from 5 to 50 requests in 30 seconds"}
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
            "cpes": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_CPES, "title": "NVD products",
                     "description": "One per line, as in NVD's CPE names: 'vendor:product' (any version), "
                                    "'vendor:product:version' or 'vendor:product:fact:<source id>.<fact key>' "
                                    "(the running version from another source's fact); 'cpe:2.3:o:vendor:product' "
                                    "for an operating system. NVD looks back at most 120 days",
                     "x-ttywall": {"order": 2, "fact_refs": "{product}:fact:{ref}", "fact_name": {
                         "label": "vendor:product (as in NVD's CPE names)", "placeholder": "e.g. kubernetes:kubernetes",
                         "pattern": "^(cpe:2\\.3:[aoh]:)?[a-z0-9][a-z0-9._-]{0,63}:[a-z0-9][a-z0-9._-]{0,63}$",
                         "error": "Type vendor:product: letters, digits, . _ - (the two names of the CPE)."}}},
            "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 14, "title": "Show new for",
                     "description": "An advisory is shown for this long after it was added to KEV or published",
                     "x-ttywall": {"order": 3, "unit": "days"}},
            "min_severity": {"enum": GHSA_LEVELS, "default": "high", "title": "Lowest severity",
                             "description": "GitHub advisories and NVD CVEs below this level are left out (not those known to be exploited)",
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
        for i, c in enumerate(options.get("cpes") or []):
            try:
                parse_cpe(c)
            except ValueError:
                return ["cpes", i], "vendor:product[:version]"
        if not ((options.get("kev", True) and needles) or options.get("packages") or options.get("cpes")):
            return ["products"], "nothing-to-watch"
        return None

    def __init__(self, now: Callable[[], float] = time.time, pause: float = PAUSE, nvd_url: str = NVD_URL,
                 nvd_pause: float | None = None) -> None:
        # nvd_url and nvd_pause are for tests only: the host is not an option
        self._now = now
        self._nvd = NvdClient(nvd_url, nvd_pause)
        self._nvd_queries = MAX_CPES  # requests for so many products per poll (a test asks for fewer)
        self._versions: dict[tuple[str, str], str] = {}  # fact-linked entries: the version last used ("" = unknown)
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
        self._nvd.load(saved.get("nvd") if isinstance(saved, dict) else None, self._now())
        feeds = saved.get("feeds") if isinstance(saved, dict) else None
        for k, e in (feeds.items() if isinstance(feeds, dict) else ()):
            if isinstance(k, str) and isinstance(e, dict) and isinstance(e.get("rows"), list) and all(
                    isinstance(r, dict) for r in e["rows"]):
                self._cache[k] = {"etag": str(e.get("etag") or ""), "lm": str(e.get("lm") or ""), "rows": e["rows"]}

    def _save(self, ctx: Context) -> None:
        if self._dirty or self._nvd.dirty:
            self._dirty = self._nvd.dirty = False
            state: dict[str, Any] = {"feeds": self._cache}
            if self._nvd.cache or self._nvd.until:
                state["nvd"] = self._nvd.data(STATE_BUDGET - len(json.dumps(state)))
            ctx.save_state(state)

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

    # ---- NVD ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _version(ctx: Context, ref: tuple[str, str]) -> str:
        """The version another source states, or "" when it is missing, not fresh or not a version. A number with a
        fraction is refused: 1.30 arrives as 1.3, which is another version."""
        state = ctx.source_state(ref[0])
        if state is not None and str(getattr(state.state, "value", state.state)) != "fresh":
            return ""
        v = ctx.fact(ref[0], ref[1])
        if not isinstance(v, (str, int)) or isinstance(v, bool):
            return ""
        v = clean(v, 40)
        return v if split_version(v) is not None else ""

    def _nvd_items(self, items: dict[str, Item], entry: Entry, rows: list[dict[str, Any]], cut: bool,
                   version: str, sev: Mapping[str, str], days: int, today: date) -> None:
        name = f"{entry.vendor}:{entry.product}"
        recent = [(r, p) for r in rows if (p := _day(r.get("published"))) is not None and 0 <= (today - p).days <= days]
        if entry.ref and not version:
            # one row, not one per CVE: without a version nothing is known to be affected or not
            key = f"nvd/version/{name}/{entry.ref[0]}.{entry.ref[1]}"
            n = sum(1 for r, _ in recent if affected("", r) is not False)
            items[key] = Item(key, name, Severity.UNKNOWN,
                              f"version not known (fact {entry.ref[1]!r} of source {entry.ref[0]!r}): "
                              f"{n} recent CVEs not checked",
                              labels={"kind": "version", "id": "", "cve": "", "product": entry.product, "kev": "",
                                      "score": "", "published": "", "level": "", "version": ""})
            return
        if cut:
            key = f"nvd/incomplete/{name}"
            items[key] = Item(key, name, Severity.UNKNOWN, "too many CVEs: the older ones were not checked",
                              labels={"kind": "incomplete", "id": "", "cve": "", "product": entry.product, "kev": "",
                                      "score": "", "published": "", "level": "", "version": version})
        seen = {i.labels.get("cve"): i for i in items.values() if i.labels["kind"] in ("kev", "ghsa")}
        for r, pub in recent:
            hit = affected(version, r)
            level = r.get("level") if r.get("level") in GHSA_LEVELS else ""
            if hit is False:
                continue
            other = seen.get(r["id"])
            if other is not None:
                if other.labels["kind"] == "kev" or not (hit and r.get("kev")):
                    continue
                items.pop(other.key, None)  # NVD knows it is exploited: that row says more than GitHub's
            score = r.get("score") if isinstance(r.get("score"), float) else None
            key = f"nvd/{r['id']}"
            what = f"{name} {version}" if version else name
            if hit is None:
                sv, why = Severity.UNKNOWN, f"may affect {what}, cannot tell"
            else:
                critical = level == "critical" or (score is not None and score >= 9.0)
                sv = Severity.parse(sev["kev"] if r.get("kev") else sev["critical"] if critical else sev["advisory"])
                why = f"affects {what}" if version else f"{name}, any version"
            old = items.get(key)
            if old is not None and (hit is None or old.labels["sure"]):  # one row per CVE; a known match wins
                continue
            items[key] = Item(key, r["id"], sv, f"{r.get('summary') or 'CVE'} ({why})",
                              labels={"kind": "nvd", "id": r["id"], "cve": r["id"],
                                      "product": entry.product if hit else f"{entry.product}?",
                                      "kev": "yes" if r.get("kev") else "",
                                      "score": "" if score is None else f"{score:.1f}", "published": pub.isoformat(),
                                      "level": level, "version": version, "sure": "" if hit is None else "yes"})

    def _versions_changed(self, ctx: Context) -> bool:
        return any((v := self._version(ctx, ref)) and v != used for ref, used in self._versions.items())

    async def collect(self, ctx: Context):  # type: ignore[override]
        """Poll every interval; a version fact that appears or changes does not wait for the next one (sources start
        side by side). Looking at a fact costs no request."""
        loop = asyncio.get_running_loop()
        while True:
            yield await self.poll(ctx)
            end = loop.time() + ctx.interval
            while (left := end - loop.time()) > 0:
                await asyncio.sleep(min(left, PENDING_STEP))
                if self._versions_changed(ctx):
                    break

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        days = int(cfg.get("days") or 14)
        floor = GHSA_LEVELS.index(cfg.get("min_severity") or "high")
        use_kev = cfg.get("kev", True)
        needles = parse_products(cfg.get("products"))
        packages = [parse_package(p) for p in cfg.get("packages") or []]
        entries = [parse_cpe(c) for c in cfg.get("cpes") or []]
        if not ((use_kev and needles) or packages or entries):
            raise ValueError("nothing to watch: list vendors/products (with the KEV catalog on), packages or "
                             "NVD products")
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

        self._nvd.keep({self._nvd.key(e, days, floor) for e in entries})
        self._versions = {}
        asked: set[str] = set()
        for e in entries:
            version = e.version
            if e.ref:
                version = self._version(ctx, e.ref)
                self._versions[e.ref] = version
            key = self._nvd.key(e, days, floor)
            if key not in asked and not self._nvd.fresh(e, days, self._now(), floor):
                if len(asked) >= self._nvd_queries:
                    continue
                asked.add(key)
            sources += 1
            try:
                rows, cut, was = await self._nvd.query(ctx, e, days, self._now(), floor)
                stale += was
                self._nvd_items(items, e, rows, cut, version, sev, days, today)
            except AuthError:
                raise
            except Exception as exc:
                errors += 1
                first = first or exc
        self._save(ctx)
        if errors and errors == sources:
            assert first is not None
            raise first
        rows_ = list(items.values())
        facts: dict[str, Any] = {
            "advisories": sum(1 for i in rows_ if i.labels["kind"] in ("kev", "ghsa", "nvd")),
            "kev": sum(1 for i in rows_ if i.labels["kind"] == "kev"), "stale": stale, "failed_feeds": errors}
        if entries:  # NVD's terms ask for this notice (docs/INTERFACES.md 30.1)
            facts.update(nvd=sum(1 for i in rows_ if i.labels["kind"] == "nvd"), credit=NOTICE,
                         credit_required=True)
        return Snapshot(items=tuple(rows_), facts=facts)

    async def test(self, ctx: Context) -> str:
        self._nvd_queries = TEST_NVD_QUERIES
        snap = await self.poll(ctx)
        few = (f" (the test asks NVD for at most {TEST_NVD_QUERIES} products)"
               if len(ctx.config.get("cpes") or []) > TEST_NVD_QUERIES else "")
        return (f"connected; {snap.facts['advisories']} advisories in the last {int(ctx.config.get('days') or 14)} "
                f"days{few}")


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
