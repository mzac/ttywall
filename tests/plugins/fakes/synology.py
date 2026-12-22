"""A fake Synology DSM Web API (synthetic data). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def disk(i: int, status: str = "normal", smart: str = "normal", temp: int = 36, model: str = "Synthetic HDD 4TB",
         **extra: Any) -> dict[str, Any]:
    return {"id": f"sata{i}", "name": f"Drive {i}", "status": status, "smart_status": smart, "temp": temp,
            "model": model, **extra}


def volume(i: int, status: str = "normal", total: int = 4_000_000_000_000, used: int = 1_000_000_000_000) -> dict[str, Any]:
    return {"id": f"volume_{i}", "status": status, "desc": f"Volume {i}", "vol_path": f"/volume{i}",
            "size": {"total": str(total), "used": str(used)}}


REDIRECT_TARGET = "/webapi/auth.cgi?passwd=synthetic-marker&_sid=synthetic-marker"


class FakeDsm(FakeBase):
    def __init__(self, user: str = "synthetic-ro", password: str = "synthetic-dsm-pw-0001") -> None:
        super().__init__()
        self.user, self.password = user, password
        self.sid = "SYNTHETIC-SID-0001"
        self.login_error: int | None = None
        self.sessions_open = 0
        self.storage: Any = {"disks": [disk(1), disk(2)], "volumes": [volume(1)],
                             "storagePools": [{"id": "reuse_1", "status": "normal", "desc": "Storage Pool 1"}]}
        self.system: Any = {"model": "DS923+", "firmware_ver": "DSM 7.2.1-69057", "sys_temp": 45,
                            "temperature_warn": False, "up_time": "1008:03:05"}
        self.usage: Any = {"cpu": {"user_load": 4, "system_load": 3, "other_load": 1}, "memory": {"real_usage": 38}}
        self.upgrade: Any = {"update": {"available": False}}
        self.backups: Any = {"task_list": [{"task_id": 1, "name": "Offsite copy", "state": "backupable",
                                            "last_bkp_result": "done", "last_bkp_time": "2027/01/14 02:00"}],
                             "total": 1}
        self.fail_apis: dict[str, int] = {}  # api -> error code
        self.raw: str | None = None
        self.status_override: int | None = None
        self.redirect = False

    def ok(self, data: Any) -> web.Response:
        return web.json_response({"success": True, "data": data})

    def err(self, code: int) -> web.Response:
        return web.json_response({"success": False, "error": {"code": code}})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        q = request.query
        if self.redirect:  # a fixed target that loops and carries a synthetic session id
            raise web.HTTPFound(REDIRECT_TARGET)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        api, method = q.get("api"), q.get("method")
        if request.path == "/webapi/auth.cgi" and api == "SYNO.API.Auth":
            if method == "login":
                if self.login_error:
                    return self.err(self.login_error)
                if q.get("account") != self.user or q.get("passwd") != self.password:
                    return self.err(400)
                self.sessions_open += 1
                return self.ok({"sid": self.sid})
            if method == "logout" and q.get("_sid") == self.sid:
                self.sessions_open -= 1
                return self.ok(None)
        if request.path != "/webapi/entry.cgi":
            return web.Response(status=404)
        if q.get("_sid") != self.sid:
            return self.err(119)
        if api in self.fail_apis:
            return self.err(self.fail_apis[api])
        table = {("SYNO.Storage.CGI.Storage", "load_info"): self.storage, ("SYNO.Core.System", "info"): self.system,
                 ("SYNO.Core.System.Utilization", "get"): self.usage, ("SYNO.Core.Upgrade.Server", "check"): self.upgrade,
                 ("SYNO.Backup.Task", "list"): self.backups}
        if (api, method) in table:
            return self.ok(table[(api, method)])
        return self.err(102)  # no such API
