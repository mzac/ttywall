"""A fake RIPEstat Data API (routing-status, rpki-validation, announced-prefixes); documentation prefixes and ASNs
only. Only GET is allowed; every request must carry ``sourceapp``."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeRipeStat(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        # prefix -> {seeing, total, origins, more_specifics}
        self.routes: dict[str, dict[str, Any]] = {
            "192.0.2.0/24": {"seeing": 330, "total": 340, "origins": [64496], "more": []},
            "2001:db8::/32": {"seeing": 300, "total": 310, "origins": [64496], "more": []},
        }
        self.rpki: dict[tuple[str, str], str] = {}  # (asn, prefix) -> status; default valid
        self.announced: dict[str, list[str]] = {"64496": ["192.0.2.0/24", "2001:db8::/32"]}
        self.withdrawn: set[str] = set()  # announced earlier in the two-week window, not now
        self.raw: str | None = None
        self.status_override: int | None = None
        self.sourceapps: set[str] = set()

    def count(self, call: str) -> int:
        return sum(1 for _, p in self.requests if p.startswith(f"/data/{call}/"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.sourceapps.add(request.query.get("sourceapp", ""))
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        res = request.query.get("resource", "")
        parts = request.path.split("/")
        call = parts[2] if len(parts) > 3 else ""
        if call == "routing-status":
            r = self.routes.get(res)
            if r is None:
                return web.json_response({"status": "error", "messages": [["error", "bad"]]}, status=400)
            fam = "v6" if ":" in res else "v4"
            vis = {"v4": {"ris_peers_seeing": 0, "total_ris_peers": 340},
                   "v6": {"ris_peers_seeing": 0, "total_ris_peers": 310}}
            vis[fam] = {"ris_peers_seeing": r["seeing"], "total_ris_peers": r["total"]}
            data = {"resource": res, "visibility": vis, "origins": [{"origin": o, "route_objects": []} for o in r["origins"]],
                    "more_specifics": [{"prefix": p, "origin": o} for p, o in r["more"]], "less_specifics": []}
            return web.json_response({"status": "ok", "data": data})
        if call == "rpki-validation":
            pfx = request.query.get("prefix", "")
            status = self.rpki.get((res, pfx), "valid")
            return web.json_response({"status": "ok", "data": {"status": status, "resource": res, "prefix": pfx,
                                                               "validating_roas": []}})
        if call == "announced-prefixes":
            asn = res.removeprefix("AS")
            end = "2026-12-19T16:00:00"
            return web.json_response({"status": "ok", "data": {
                "resource": asn, "query_starttime": "2026-12-05T16:00:00", "query_endtime": end, "prefixes": [
                    {"prefix": p, "timelines": [{"starttime": "2026-12-05T16:00:00",
                                                 "endtime": "2026-12-10T08:00:00" if p in self.withdrawn else end}]}
                    for p in self.announced.get(asn, [])]}})
        return web.json_response({"status": "error"}, status=404)
