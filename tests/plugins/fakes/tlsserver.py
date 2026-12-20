"""A fake TLS service (synthetic): plain TLS, SMTP STARTTLS or IMAP STARTTLS, with certificates made by the openssl
command line tool in a temporary directory. Records the SNI name and what a client sends after the handshake."""

from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess
from pathlib import Path

EC = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]


def _run(*args: str, cwd: Path) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def have_openssl() -> bool:
    return shutil.which("openssl") is not None


class Pki:
    """A private CA, a leaf for ``localhost`` signed by it (valid ``days`` days), a leaf for another name, and a
    self-signed leaf."""

    def __init__(self, d: Path, days: int = 40) -> None:
        self.dir = d
        _run("req", "-x509", *EC, "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=Example Test CA", "-days", "400",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", cwd=d)
        for name, cn in (("good", "localhost"), ("wrongname", "other.example.com")):
            _run("req", "-new", *EC, "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", f"/CN={cn}",
                 "-addext", f"subjectAltName=DNS:{cn}", cwd=d)
            _run("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
                 "-days", str(days), "-copy_extensions", "copy", "-out", f"{name}.pem", cwd=d)
        _run("req", "-x509", *EC, "-keyout", "self.key", "-out", "self.pem", "-subj", "/CN=localhost", "-days", str(days),
             "-addext", "subjectAltName=DNS:localhost", cwd=d)

    @property
    def ca(self) -> str:
        return str(self.dir / "ca.pem")

    def context(self, name: str) -> ssl.SSLContext:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(self.dir / f"{name}.pem", self.dir / f"{name}.key")
        return c


class FakeTls:
    def __init__(self, ctx: ssl.SSLContext, mode: str = "tls") -> None:
        self.ctx, self.mode = ctx, mode
        self.sni: list[str | None] = []
        self.received: list[bytes] = []
        self.commands: list[bytes] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.offer_starttls = True
        self.silent = False
        self.violations: list[bytes] = []   # application data received after a handshake

    async def start(self) -> None:
        if self.mode == "tls":
            self.ctx.sni_callback = lambda sock, name, c: self.sni.append(name)
            self.server = await asyncio.start_server(self._tls, "127.0.0.1", 0, ssl=self.ctx)
        else:
            self.server = await asyncio.start_server(self._plain, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self.server
        self.server.close()
        await self.server.wait_closed()

    async def _tls(self, reader, writer) -> None:
        try:
            data = await asyncio.wait_for(reader.read(100), 0.2)
            self.received.append(data)
            if data:
                self.violations.append(data)
        except asyncio.TimeoutError:
            pass
        writer.close()

    async def _plain(self, reader, writer) -> None:
        smtp = self.mode == "smtp"
        try:
            if self.silent:
                await reader.read()   # until the client gives up
                return
            writer.write(b"220 mail.example.com ESMTP\r\n" if smtp else b"* OK IMAP ready\r\n")
            while True:
                line = await reader.readline()
                if not line:
                    return
                self.commands.append(line.strip())
                up = line.strip().upper()
                if smtp and up.startswith(b"EHLO"):
                    writer.write(b"250-mail.example.com\r\n" + (b"250-STARTTLS\r\n" if self.offer_starttls else b"") + b"250 SIZE 100\r\n")
                elif smtp and up == b"STARTTLS":
                    writer.write(b"220 go ahead\r\n")
                    await writer.drain()
                    await self._upgrade(reader, writer)
                    return
                elif not smtp and up.endswith(b"STARTTLS"):
                    writer.write(b"a1 OK begin TLS\r\n")
                    await writer.drain()
                    await self._upgrade(reader, writer)
                    return
                else:
                    writer.write(b"500 what\r\n" if smtp else b"a1 BAD\r\n")
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    async def _upgrade(self, reader, writer) -> None:
        loop = asyncio.get_running_loop()
        transport = writer.transport
        proto = transport.get_protocol()
        new = await loop.start_tls(transport, proto, self.ctx, server_side=True)
        if new is not None:
            await asyncio.sleep(0.2)
            new.close()
