"""The server's TLS certificate for the display listener (3.7).

Either the files the operator gave (``TTYWALL_TLS_CERT_FILE`` / ``TTYWALL_TLS_KEY_FILE``) or a self-signed
ECDSA P-256 certificate created once in ``<data dir>/tls/`` (10 years; it is part of backups). Displays pin
the SHA-256 of the certificate's DER form, so the fingerprint is what the web interface shows.
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import logging
import os
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("ttywall.tls")

CERT_NAME, KEY_NAME = "server.crt", "server.key"
VALID_YEARS = 10


@dataclass(frozen=True)
class TlsMaterial:
    cert_file: str
    key_file: str
    fingerprint: str  # lowercase hex SHA-256 of the DER certificate
    self_signed: bool

    @property
    def pin(self) -> str:
        return "sha256:" + self.fingerprint

    def context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cert_file, self.key_file)
        return ctx


_NOT_AFTER: dict[str, tuple[tuple[int, int], float | None]] = {}


def not_after(path: str) -> float | None:
    """When the (first) certificate in the PEM file expires, seconds since the epoch; None when it cannot be read.
    Cached per path and file (mtime, size): every page's warnings ask (#251)."""
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    hit = _NOT_AFTER.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        from cryptography import x509

        t: float | None = x509.load_pem_x509_certificate(Path(path).read_bytes()).not_valid_after_utc.timestamp()
    except Exception:  # noqa: BLE001 - only a warning on Overview
        t = None
    if len(_NOT_AFTER) > 16:
        _NOT_AFTER.clear()
    _NOT_AFTER[path] = (sig, t)
    return t


def fingerprint_of_pem(path: str) -> str:
    der = ssl.PEM_cert_to_DER_cert(Path(path).read_text(encoding="ascii", errors="replace").split(
        "-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n")
    return hashlib.sha256(der).hexdigest()


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _create(cert: Path, key: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ttywall")])
    now = datetime.datetime.now(datetime.timezone.utc)
    sans: list[x509.GeneralName] = [x509.DNSName("localhost"), x509.DNSName("ttywall"),
                                    x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        host = socket.gethostname()
        if host and host not in ("localhost", "ttywall"):
            sans.append(x509.DNSName(host))
    except (OSError, ValueError):
        pass
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=365 * VALID_YEARS + 3))
         .add_extension(x509.SubjectAlternativeName(sans), critical=False)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .sign(k, hashes.SHA256()))
    _write_private(key, k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    os.chmod(cert, 0o644)


def ensure_certificate(data_dir: str | None, cert_file: str | None = None,
                       key_file: str | None = None) -> TlsMaterial | None:
    """The certificate to serve. None when there is nowhere to keep one (no data directory, no files given):
    the TLS listener then stays off."""
    if cert_file and key_file:
        return TlsMaterial(cert_file, key_file, fingerprint_of_pem(cert_file), self_signed=False)
    if cert_file or key_file:
        raise ValueError("TTYWALL_TLS_CERT_FILE and TTYWALL_TLS_KEY_FILE must be set together")
    if not data_dir:
        return None
    d = Path(data_dir) / "tls"
    d.mkdir(parents=True, exist_ok=True)
    cert, key = d / CERT_NAME, d / KEY_NAME
    if not (cert.exists() and key.exists()):
        _create(cert, key)
        log.info("created a self-signed certificate in %s", d)
    return TlsMaterial(str(cert), str(key), fingerprint_of_pem(str(cert)), self_signed=True)


# ---- a planned certificate change (3.7): stage the next certificate, announce its pin, then switch ------------

NEXT_CERT_NAME, NEXT_KEY_NAME = "next.crt", "next.key"
OLD_CERT_NAME, OLD_KEY_NAME = "previous.crt", "previous.key"


def staged(data_dir: str | None) -> TlsMaterial | None:
    """The staged next certificate, or None."""
    if not data_dir:
        return None
    d = Path(data_dir) / "tls"
    cert, key = d / NEXT_CERT_NAME, d / NEXT_KEY_NAME
    if not (cert.exists() and key.exists()):
        return None
    try:
        return TlsMaterial(str(cert), str(key), fingerprint_of_pem(str(cert)), self_signed=_self_issued(cert))
    except (OSError, ValueError):
        return None


def _self_issued(path: Path) -> bool:
    try:
        from cryptography import x509

        c = x509.load_pem_x509_certificate(path.read_bytes())
        return c.issuer == c.subject
    except Exception:  # noqa: BLE001 - only a label on Settings > Display connection
        return False


def in_data_dir(material: TlsMaterial, data_dir: str | None) -> bool:
    """True when the served certificate is ttywall's own file in ``<data dir>/tls`` (not TTYWALL_TLS_CERT_FILE):
    only then can a staged certificate be promoted in place and survive a restart."""
    if not data_dir:
        return False
    try:
        return Path(material.cert_file).resolve() == (Path(data_dir) / "tls" / CERT_NAME).resolve()
    except OSError:
        return False


def resume_staged(data_dir: str | None, current: TlsMaterial | None) -> TlsMaterial | None:
    """At start: the staged certificate whose pin must be announced again, or None. A staged certificate that is
    already the one served (the operator pointed TTYWALL_TLS_CERT_FILE at it, or installed it there) is done: its
    files are removed unless they are the served files themselves."""
    nxt = staged(data_dir)
    if nxt is None or current is None:
        return None
    if nxt.pin != current.pin:
        return nxt
    try:
        same = Path(nxt.cert_file).resolve() == Path(current.cert_file).resolve()
    except OSError:
        same = True
    if not same:
        discard(data_dir)
    return None


def stage(data_dir: str, cert_pem: str | None = None, key_pem: str | None = None) -> TlsMaterial:
    """Stage the next certificate: the PEM files given (checked: the key must belong to the certificate) or a newly
    generated self-signed one. Raises ValueError for unusable input."""
    d = Path(data_dir) / "tls"
    d.mkdir(parents=True, exist_ok=True)
    cert, key = d / NEXT_CERT_NAME, d / NEXT_KEY_NAME
    if bool(cert_pem) != bool(key_pem):
        raise ValueError("give both the certificate and the key, or neither (to generate one)")
    if cert_pem and key_pem:
        _write_private(key, key_pem.encode("ascii", "replace"))
        cert.write_bytes(cert_pem.encode("ascii", "replace"))
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(cert), str(key))
            fingerprint_of_pem(str(cert))
        except (ssl.SSLError, ValueError, OSError) as e:
            discard(data_dir)
            raise ValueError("the certificate and key are not a usable pair") from e
        os.chmod(cert, 0o644)
        self_signed = False
    else:
        _create(cert, key)
        self_signed = True
    m = staged(data_dir)
    if m is None:
        raise ValueError("the staged certificate could not be read back")
    return TlsMaterial(m.cert_file, m.key_file, m.fingerprint, self_signed)


def discard(data_dir: str | None) -> bool:
    if not data_dir:
        return False
    d, gone = Path(data_dir) / "tls", False
    for n in (NEXT_CERT_NAME, NEXT_KEY_NAME):
        try:
            (d / n).unlink()
            gone = True
        except FileNotFoundError:
            pass
    return gone


def promote(data_dir: str) -> TlsMaterial:
    """Make the staged certificate the served one: the current files move to ``previous.*``, the staged ones become
    ``server.*``. Returns the new material."""
    nxt = staged(data_dir)
    if nxt is None:
        raise ValueError("no certificate is staged")
    d = Path(data_dir) / "tls"
    for cur, old in ((CERT_NAME, OLD_CERT_NAME), (KEY_NAME, OLD_KEY_NAME)):
        if (d / cur).exists():
            os.replace(d / cur, d / old)
    os.replace(d / NEXT_KEY_NAME, d / KEY_NAME)
    os.replace(d / NEXT_CERT_NAME, d / CERT_NAME)
    return TlsMaterial(str(d / CERT_NAME), str(d / KEY_NAME), nxt.fingerprint, self_signed=nxt.self_signed)
