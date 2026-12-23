"""The self-signed certificate of the display listener (3.4): made once, kept, fingerprint shown."""

from __future__ import annotations

import hashlib
import ssl
from pathlib import Path

import pytest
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


def test_staged_certificate_is_promoted_and_kept_across_restarts(tmp_path):
    """A planned change (3.7): twice in a row, each time the promoted certificate is what a restart serves."""
    d = str(tmp_path)
    cur = tls.ensure_certificate(d, None, None)
    for _ in range(2):
        nxt = tls.stage(d)
        assert nxt.self_signed and nxt.pin != cur.pin and tls.staged(d).pin == nxt.pin
        assert tls.in_data_dir(cur, d)
        cur = tls.promote(d)
        assert cur.pin == nxt.pin and tls.staged(d) is None and tls.in_data_dir(cur, d)
        assert tls.ensure_certificate(d, None, None).pin == nxt.pin
    assert (tmp_path / "tls" / "previous.crt").exists()


def test_resume_staged_after_a_restart(tmp_path):
    d = str(tmp_path / "data")
    cur = tls.ensure_certificate(d, None, None)
    nxt = tls.stage(d)
    assert tls.resume_staged(d, cur).pin == nxt.pin  # still to be announced
    # the operator installed the staged files under TTYWALL_TLS_CERT_FILE and restarted: the change is done
    own = tmp_path / "own"
    own.mkdir()
    (own / "c.pem").write_bytes(Path(nxt.cert_file).read_bytes())
    (own / "k.pem").write_bytes(Path(nxt.key_file).read_bytes())
    env = tls.ensure_certificate(d, str(own / "c.pem"), str(own / "k.pem"))
    assert not tls.in_data_dir(env, d)
    assert tls.resume_staged(d, env) is None and tls.staged(d) is None
    # pointed straight at the staged files: they stay
    nxt = tls.stage(d)
    env = tls.ensure_certificate(d, nxt.cert_file, nxt.key_file)
    assert tls.resume_staged(d, env) is None and tls.staged(d) is not None


def test_stage_refuses_a_key_that_does_not_match(tmp_path):
    d = str(tmp_path)
    a, b = tls.stage(str(tmp_path / "a")), tls.stage(str(tmp_path / "b"))
    with pytest.raises(ValueError):
        tls.stage(d, Path(a.cert_file).read_text(), Path(b.key_file).read_text())
    assert tls.staged(d) is None


def test_about_shows_the_staged_certificate_and_who_was_told():
    from ttywall.web.pages import tls_rows

    doc = {"tls": {"fingerprint_sha256": "a" * 64, "pin": "sha256:" + "a" * 64, "self_signed": True},
           "tls_next": {"fingerprint_sha256": "b" * 64, "pin": "sha256:" + "b" * 64,
                        "announced_to": ["desk-1"], "connected": ["desk-1", "desk-2"]}}
    rows = dict(tls_rows(doc))
    assert rows["Next certificate (staged) SHA-256"] == "b" * 64
    assert rows["Next pin announced to"] == "desk-1" and rows["Connected, not yet told"] == "desk-2"


def test_status_pins_are_checked():
    from ttywall.transport.displayws import _clean_status

    good = "sha256:" + "c" * 64
    assert _clean_status({"screen": "on", "pins": [good, "sha256:XY", 5, good.upper()]})["pins"] == [good]
    assert _clean_status({"screen": "on", "pins": "nope"})["pins"] == []
    assert "pins" not in _clean_status({"screen": "on"})  # an older client: announced to only


def test_not_after_is_read_and_cached(tmp_path):
    m = tls.ensure_certificate(str(tmp_path))
    t = tls.not_after(m.cert_file)
    assert t is not None and t > 0
    assert tls.not_after(m.cert_file) == t
    assert tls.not_after(str(tmp_path / "missing.crt")) is None
    bad = tmp_path / "bad.crt"
    bad.write_text("not a certificate")
    assert tls.not_after(str(bad)) is None


def test_expiry_warning(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from ttywall.settings import backup
    from ttywall.web import api_config, pages

    monkeypatch.setattr(backup, "staleness", lambda db, d: None)
    m = tls.ensure_certificate(str(tmp_path))
    ctx = SimpleNamespace(tls=m, data_dir=str(tmp_path), auth=SimpleNamespace(setup_pending=False), readonly=False,
                          settings=SimpleNamespace(secret_info=lambda: [], db=None, list_objects=lambda *a, **k: [],
                                                       get_section=lambda *a: None), restore_staged=False,
                          plugin_registry=None, config_getter=lambda: SimpleNamespace(allow_plaintext_displays=False))
    assert api_config.tls_expiry(ctx)["days"] > 3000  # the generated one lasts years: no warning
    assert not [w for w in pages.warnings(ctx) if "TLS" in w]
    days = {"v": 30}
    monkeypatch.setattr(api_config, "tls_expiry", lambda c: {"not_after": 0, "days": days["v"]})
    assert [w for w in pages.warnings(ctx) if "expires in 30 days: stage the next one under Settings > Display connection" in w]
    days["v"] = -2
    assert [w for w in pages.warnings(ctx) if "has expired" in w]
    ctx.data_dir = str(tmp_path / "elsewhere")  # a certificate from TTYWALL_TLS_CERT_FILE
    assert [w for w in pages.warnings(ctx) if "TTYWALL_TLS_CERT_FILE" in w]
