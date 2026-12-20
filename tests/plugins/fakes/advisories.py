"""A fake CISA KEV feed and GitHub /advisories list (synthetic advisories). Only GET is allowed; ETag is honoured."""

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

    def count(self, prefix: str) -> int:
        return sum(1 for _, p in self.requests if p.startswith(prefix))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.auth_seen.append(request.headers.get("Authorization", ""))
        if self.status_override:
            return web.Response(status=self.status_override)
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
