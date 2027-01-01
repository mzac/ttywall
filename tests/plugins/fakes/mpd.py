"""A fake MPD server (synthetic songs). It records every command line it is sent."""
from __future__ import annotations

import asyncio
import shlex

SONGS = (
    {"file": "music/low-tide/01 lanterns.flac", "Title": "Paper Lanterns Over the Harbour", "Artist": "The Quiet Ferries",
     "Album": "Low Tide Radio", "Date": "2019-05-01", "duration": "246.000"},
    {"file": "music/salt.flac", "Title": "Salt Road", "Artist": "Ines Marrow", "duration": "221.0"},
    {"file": "music/sky.flac", "Title": "Half a Sky", "Artist": "Tin Orchard", "Time": "312"},
    {"file": "music/waltz.flac", "Title": "Cartographer's Waltz", "Artist": "Odd Bellamy Trio", "duration": "363"},
    {"file": "music/kettle.flac", "Title": "Kettle Blues", "Artist": "Odd Bellamy Trio", "duration": "248"},
)


class FakeMpd:
    def __init__(self) -> None:
        self.host, self.port = "127.0.0.1", 0
        self.password = ""
        self.state, self.pos, self.elapsed, self.random = "play", 0, 12.5, "0"
        self.songs = [dict(s) for s in SONGS]
        self.commands: list[str] = []
        self.violations: list[str] = []       # commands that are not a read
        self.connections = 0
        self.garbage = False
        self.silent = False                   # accepts the connection and says nothing
        self.short_queue = False              # the queue got shorter after ``status``
        self.idlers: list[asyncio.Event] = []
        self._server: asyncio.base_events.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, self.host, 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server
        self._server.close()
        for w in list(self._writers):
            w.close()
        for e in self.idlers:
            e.set()

    def change(self) -> None:
        for e in self.idlers:
            e.set()

    def _song(self, i: int) -> str:
        return "".join(f"{k}: {v}\n" for k, v in self.songs[i].items()) + f"Pos: {i}\n"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        changed = asyncio.Event()
        self.idlers.append(changed)
        if self.silent:
            await changed.wait()
        writer.write(b"garbage\n" if self.garbage else b"OK MPD 0.23.5\n")
        authed = not self.password
        try:
            while line := (await reader.readline()).decode():
                self.commands.append(line.rstrip("\n"))
                name, *args = shlex.split(line)
                if name not in ("password", "status", "currentsong", "playlistinfo", "idle"):
                    self.violations.append(name)
                out = ""
                if name == "password":
                    if args != [self.password]:
                        writer.write(b"ACK [3@0] {password} incorrect password\n")
                        continue
                    authed = True
                elif not authed:
                    writer.write(f"ACK [4@0] {{{name}}} you don't have permission for \"{name}\"\n".encode())
                    continue
                elif name == "status":
                    out = f"repeat: 0\nrandom: {self.random}\nstate: {self.state}\n"
                    if self.state != "stop":
                        out += f"song: {self.pos}\nelapsed: {self.elapsed}\n"
                        if self.pos + 1 < len(self.songs):
                            out += f"nextsong: {self.pos + 1}\n"
                elif name == "currentsong":
                    out = "" if self.state == "stop" else self._song(self.pos)
                elif name == "playlistinfo" and self.short_queue:
                    writer.write(b"ACK [2@0] {playlistinfo} Bad song index\n")
                    continue
                elif name == "playlistinfo":
                    a, _, b = args[0].partition(":")
                    out = "".join(self._song(i) for i in range(int(a), min(int(b), len(self.songs))))
                elif name == "idle":
                    await changed.wait()
                    changed.clear()
                    out = "changed: player\n"
                else:
                    writer.write(f"ACK [5@0] {{}} unknown command \"{name}\"\n".encode())
                    continue
                writer.write((out + "OK\n").encode())
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
