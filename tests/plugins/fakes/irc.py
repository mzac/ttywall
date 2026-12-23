"""Fake IRC server (synthetic data): CAP, SASL PLAIN, registration, JOIN, and lines pushed to the client. Records
every line a client sends."""

from __future__ import annotations

import asyncio
import base64
import ssl

from ttywall.plugins._irc import ALLOWED

PASSWORD = "SYNTHETIC-irc-pass"


class FakeIrc:
    def __init__(self) -> None:
        self.received: list[str] = []
        self.caps = "server-time message-tags sasl=PLAIN"
        self.refuse: dict[str, str] = {}  # channel -> numeric
        self.replay: dict[str, str] = {}  # channel -> a raw line sent right after the join, as a bouncer does
        self.taken: set[str] = set()
        self.joined: list[str] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.writers: list[asyncio.StreamWriter] = []

    async def start(self, ssl_context: ssl.SSLContext | None = None) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0, ssl=ssl_context)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in self.writers:
            w.close()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    def push(self, raw: str) -> None:
        self.writers[-1].write(raw.encode() + b"\r\n")

    @property
    def violations(self) -> list[str]:
        """Every line a read-only client must never send."""
        return [line for line in self.received if line.split(" ", 1)[0] not in ALLOWED]

    def commands(self) -> set[str]:
        return {line.split(" ", 1)[0] for line in self.received}

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)

        def say(text: str) -> None:
            writer.write(f":irc.example.com {text}\r\n".encode())

        nick, user, cap, auth = "", False, False, ""
        welcomed = False
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    return
                line = raw.decode().rstrip("\r\n")
                self.received.append(line)
                command, _, rest = line.partition(" ")
                if command == "CAP" and rest.startswith("LS"):
                    cap = True
                    say(f"CAP * LS :{self.caps}")
                elif command == "CAP" and rest.startswith("REQ"):
                    say(f"CAP * ACK {rest[4:]}")
                elif command == "CAP" and rest == "END":
                    cap = False
                elif command == "AUTHENTICATE" and rest == "PLAIN":
                    writer.write(b"AUTHENTICATE +\r\n")
                elif command == "AUTHENTICATE":
                    auth = base64.b64decode(rest).decode()
                    ok = auth.split("\0")[1:] == ["wall", PASSWORD]
                    say(f"903 {nick} :ok" if ok else f"904 {nick} :SASL authentication failed")
                elif command == "NICK":
                    if rest in self.taken:
                        say(f"433 * {rest} :Nickname is already in use")
                    else:
                        nick = rest
                elif command == "USER":
                    user = True
                elif command == "JOIN":
                    if rest in self.refuse:
                        say(f"{self.refuse[rest]} {nick} {rest} :no")
                    else:
                        self.joined.append(rest)
                        writer.write(f":{nick}!u@host.example.com JOIN {rest}\r\n".encode())
                        if rest in self.replay:
                            writer.write(self.replay[rest].encode() + b"\r\n")
                elif command == "QUIT":
                    return
                if nick and user and not cap and not welcomed:
                    welcomed = True
                    say(f"001 {nick} :Welcome")
        except ConnectionError:
            pass
        finally:
            writer.close()
