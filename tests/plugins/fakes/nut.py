"""A fake NUT ``upsd`` (synthetic data). Only the read protocol is answered; any other command is a violation."""

from __future__ import annotations

import asyncio
from typing import Any


class FakeNut:
    READ = ("USERNAME", "PASSWORD", "LIST", "LOGOUT")

    def __init__(self, user: str | None = None, password: str = "synthetic-nut-pw-0001") -> None:
        self.user, self.password = user, password  # user None: no login needed
        self.ups: dict[str, dict[str, str]] = {
            "ups-rack": {"ups.status": "OL CHRG", "battery.charge": "100", "battery.runtime": "1800",
                         "ups.load": "23", "device.model": "Synthetic 1500", "ups.mfr": "Example"}}
        self.stale: set[str] = set()
        self.no_driver: set[str] = set()
        self.commands: list[str] = []
        self.violations: list[str] = []
        self.hang = False
        self.server: asyncio.AbstractServer | None = None
        self.host, self.port = "127.0.0.1", 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._client, self.host, 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        authed_user: str | None = None
        logged = self.user is None
        try:
            while line := await r.readline():
                if self.hang:
                    await asyncio.sleep(3)  # longer than the 2 s timeout the tests use
                cmd = line.decode().strip()
                verb = cmd.split(" ", 1)[0]
                self.commands.append("PASSWORD ***" if verb == "PASSWORD" else cmd)
                if verb not in self.READ:
                    self.violations.append(cmd)
                    w.write(b"ERR UNKNOWN-COMMAND\n")
                elif verb == "USERNAME":
                    authed_user = cmd.split(" ", 1)[1]
                    w.write(b"OK\n")
                elif verb == "PASSWORD":
                    logged = authed_user == self.user and cmd.split(" ", 1)[1] == self.password
                    w.write(b"OK\n" if logged else b"ERR ACCESS-DENIED\n")
                elif verb == "LOGOUT":
                    w.write(b"OK Goodbye\n")
                    break
                elif not logged:
                    w.write(b"ERR ACCESS-DENIED\n")
                elif cmd == "LIST UPS":
                    w.write(b"BEGIN LIST UPS\n")
                    for n in self.ups:
                        w.write(f'UPS {n} "Synthetic UPS {n}"\n'.encode())
                    w.write(b"END LIST UPS\n")
                elif cmd.startswith("LIST VAR "):
                    n = cmd[9:]
                    if n not in self.ups:
                        w.write(b"ERR UNKNOWN-UPS\n")
                    elif n in self.no_driver:
                        w.write(b"ERR DRIVER-NOT-CONNECTED\n")
                    elif n in self.stale:
                        w.write(b"ERR DATA-STALE\n")
                    else:
                        w.write(f"BEGIN LIST VAR {n}\n".encode())
                        for k, v in self.ups[n].items():
                            w.write(f'VAR {n} {k} "{v}"\n'.encode())
                        w.write(f"END LIST VAR {n}\n".encode())
                else:
                    self.violations.append(cmd)
                    w.write(b"ERR UNKNOWN-COMMAND\n")
                await w.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            w.close()
