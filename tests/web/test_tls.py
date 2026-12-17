"""The self-signed certificate of the display listener (3.4): made once, kept, fingerprint shown."""

from __future__ import annotations

import hashlib
import ssl
from pathlib import Path

from cryptography import x509

from ttywall.web import tls


def test_certificate_is_made_once_and_kept(tmp_path):
    a = tls.ensure_certificate(str(tmp_path), None, None)
    assert a.self_signed and a.pin.startswith("sha256:") and len(a.pin) == 7 + 64
    crt, key = tmp_path / "tls" / "server.crt", tmp_path / "tls" / "server.key"
    assert crt.exists() and oct(key.stat().st_mode & 0o777) == "0o600"
    der = ssl.PEM_cert_to_DER_cert(crt.read_text())
    assert a.pin == "sha256:" + hashlib.sha256(der).hexdigest()
    cert = x509.load_der_x509_certificate(der)
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days >= 3650 - 2
    b = tls.ensure_certificate(str(tmp_path), None, None)
    assert b.pin == a.pin  # a restart keeps the identity (displays pinned it)
    assert a.context() is not None


def test_no_data_dir_no_certificate(tmp_path):
    assert tls.ensure_certificate(None, None, None) is None


def test_own_certificate_files_are_used_not_replaced(tmp_path):
    first = tls.ensure_certificate(str(tmp_path / "a"), None, None)
    crt, key = Path(tmp_path / "a/tls/server.crt"), Path(tmp_path / "a/tls/server.key")
    mine = tls.ensure_certificate(str(tmp_path / "b"), str(crt), str(key))
    assert mine.pin == first.pin and not (tmp_path / "b" / "tls").exists()
