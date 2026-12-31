"""A fake CISA KEV feed, GitHub /advisories list and NVD CVE API (synthetic advisories). Only GET is allowed; ETag is
honoured."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

KEV: list[dict[str, Any]] = [
    {"cveID": "CVE-2026-1001", "vendorProject": "ExampleVendor", "product": "Gateway", "vulnerabilityName": "ExampleVendor Gateway Auth Bypass",
     "dateAdded": "2026-12-15", "knownRansomwareCampaignUse": "Known"},
    {"cveID": "CVE-2026-1002", "vendorProject": "Sample Corp", "product": "Mail Server", "vulnerabilityName": "Sample Mail Server RCE",
     "dateAdded": "2026-12-10", "knownRansomwareCampaignUse": "Unknown"},
    {"cveID": "CVE-2025-0900", "vendorProject": "ExampleVendor", "product": "Gateway", "vulnerabilityName": "Old one",
     "dateAdded": "2025-06-01", "knownRansomwareCampaignUse": "Unknown"},
    {"cveID": "CVE-2026-1003", "vendorProject": "Other Inc", "product": "Widget", "vulnerabilityName": "Not watched",
     "dateAdded": "2026-12-18", "knownRansomwareCampaignUse": "Unknown"},
]
GHSA: dict[str, list[dict[str, Any]]] = {
    "pip/exampledjango": [
        {"ghsa_id": "GHSA-aaaa-bbbb-cccc", "cve_id": "CVE-2026-2001", "summary": "Example SQL injection", "severity": "critical",
         "cvss": {"score": 9.8}, "published_at": "2026-12-17T10:00:00Z"},
        {"ghsa_id": "GHSA-dddd-eeee-ffff", "cve_id": None, "summary": "Example XSS", "severity": "high",
         "cvss": {"score": 7.1}, "published_at": "2026-12-12T10:00:00Z"},
        {"ghsa_id": "GHSA-gggg-hhhh-iiii", "cve_id": None, "summary": "Minor thing", "severity": "low",
         "cvss": {"score": 2.0}, "published_at": "2026-12-18T10:00:00Z"},
        {"ghsa_id": "GHSA-jjjj-kkkk-llll", "cve_id": "CVE-2020-1", "summary": "Ancient", "severity": "critical",
         "cvss": {"score": 9.9}, "published_at": "2020-01-01T10:00:00Z"},
        {"ghsa_id": "GHSA-mmmm-nnnn-oooo", "cve_id": "CVE-2026-1001", "summary": "Same as the KEV one", "severity": "high",
         "cvss": None, "published_at": "2026-12-16T10:00:00Z"},
        {"ghsa_id": "GHSA-pppp-qqqq-rrrr", "cve_id": None, "summary": "Withdrawn", "severity": "critical",
         "cvss": {"score": 9.0}, "published_at": "2026-12-16T10:00:00Z", "withdrawn_at": "2026-12-17T00:00:00Z"},
    ],
    "npm/examplelib": [],
}


def cpe(product: str, version: str = "*", update: str = "*", vulnerable: bool = True, part: str = "a",
        **bounds: str) -> dict[str, Any]:
    return {"vulnerable": vulnerable, "criteria": f"cpe:2.3:{part}:{product}:{version}:{update}:*:*:*:*:*:*", **bounds}


def cve(cid: str, matches: list[dict[str, Any]] | None, score: float | None = 7.5, level: str = "HIGH",
        published: str = "2026-12-15T10:00:00.000", **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"id": cid, "published": published, "vulnStatus": "Analyzed",
                           "descriptions": [{"lang": "es", "value": "otro"}, {"lang": "en", "value": f"Example flaw {cid[-4:]}"}],
                           **extra}
    if score is not None:
        out["metrics"] = {"cvssMetricV31": [{"type": "Primary", "cvssData": {"baseScore": score, "baseSeverity": level}}]}
    if matches is not None:
        out["configurations"] = [{"nodes": [{"operator": "OR", "negate": False, "cpeMatch": matches}]}]
    return out


SERVER = "example:server"
NVD: dict[str, list[dict[str, Any]]] = {
    "cpe:2.3:a:example:server": [
        cve("CVE-2026-3001", [cpe(SERVER, versionStartIncluding="2.0", versionEndExcluding="2.4.2")], 9.8, "CRITICAL"),
        cve("CVE-2026-3002", [cpe(SERVER, "1.9.0")], 5.0, "HIGH"),
        cve("CVE-2026-3003", [cpe(SERVER, versionEndIncluding="1.5")]),
        cve("CVE-2026-3004", [cpe(SERVER, vulnerable=False)]),  # only the platform of another product's flaw
        cve("CVE-2026-3005", [cpe(SERVER)], 3.0, "LOW"),
        cve("CVE-2026-3006", None, None),  # not analysed
        cve("CVE-2026-3007", [cpe(SERVER)], vulnStatus="Rejected"),
        cve("CVE-2025-3008", [cpe(SERVER)], published="2025-01-01T00:00:00.000"),
    ],
}


class FakeAdvisories(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.kev = [dict(r) for r in KEV]
        self.ghsa = {k: [dict(r) for r in v] for k, v in GHSA.items()}
        self.version = 1
        self.status_override: int | None = None
        self.raw: str | None = None
        self.not_modified = 0
        self.auth_seen: list[str] = []
        self.nvd = {k: list(v) for k, v in NVD.items()}
        self.nvd_status: int | None = None
        self.nvd_headers: dict[str, str] = {}
        self.nvd_queries: list[dict[str, str]] = []
        self.api_keys: list[str] = []
        self.page = 2000

    def count(self, prefix: str) -> int:
        return sum(1 for _, p in self.requests if p.startswith(prefix))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.auth_seen.append(request.headers.get("Authorization", ""))
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path == "/rest/json/cves/2.0":
            q = dict(request.query)
            self.nvd_queries.append(q)
            self.api_keys.append(request.headers.get("apiKey", ""))
            if self.nvd_status:
                return web.Response(status=self.nvd_status, headers=self.nvd_headers)
            rows = self.nvd.get(q["virtualMatchString"], [])
            start, size = int(q["startIndex"]), min(int(q["resultsPerPage"]), self.page)
            return web.json_response({"resultsPerPage": size, "startIndex": start, "totalResults": len(rows),
                                      "vulnerabilities": [{"cve": c} for c in rows[start:start + size]]})
        etag = f'"v{self.version}"'
        if request.headers.get("If-None-Match") == etag:
            self.not_modified += 1
            return web.Response(status=304, headers={"ETag": etag})
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/kev.json":
            return web.json_response({"title": "fake", "vulnerabilities": self.kev}, headers={"ETag": etag})
        if request.path == "/advisories":
            key = f"{request.query.get('ecosystem')}/{request.query.get('affects')}"
            if key not in self.ghsa:
                return web.json_response([], headers={"ETag": etag})
            return web.json_response(self.ghsa[key], headers={"ETag": etag})
        return web.json_response({"error": "not found"}, status=404)
