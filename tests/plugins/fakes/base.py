"""Common parts of the S2 fake servers: start/stop (optionally TLS), a request log, in-flight accounting."""

from __future__ import annotations

import asyncio
import datetime
import ssl
from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer


class FakeBase:
    """Subclasses implement ``handle(request) -> Response``. ``requests`` is (method, path_qs);
    ``violations`` is every request a read-only plugin must never make (``allowed`` decides)."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.violations: list[tuple[str, str]] = []
        self.inflight = 0
        self.max_inflight = 0
        self.delay = 0.0  # seconds every answer is held back (concurrency tests)
        self.server: TestServer | None = None
        self.url = ""

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        raise NotImplementedError

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, request.path_qs))
        if not self.allowed(request.method, request.path):
            self.violations.append((request.method, request.path))
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            return await self.handle(request)
        finally:
            self.inflight -= 1

    async def start(self, ssl_context: ssl.SSLContext | None = None, port: int | None = None) -> str:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        kw: dict[str, Any] = {"scheme": "https"} if ssl_context else {}
        if port:
            kw["port"] = port
        self.server = TestServer(app, **kw)
        await self.server.start_server(**({"ssl": ssl_context} if ssl_context else {}))
        self.url = f"{'https' if ssl_context else 'http'}://127.0.0.1:{self.server.port}"
        return self.url

    async def stop(self) -> None:
        if self.server is not None:
            await self.server.close()
            self.server = None

    async def restart(self) -> str:
        port = self.server.port if self.server else None
        await self.stop()
        return await self.start(port=port)


def self_signed(directory: Path) -> tuple[ssl.SSLContext, Path]:
    """A synthetic CA-less self-signed certificate for 127.0.0.1 (also its own CA file) -> (server context, cert path)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import ipaddress

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-ca.example.com")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    return ctx, cert_path
