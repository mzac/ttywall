"""certs plugin: certificate expiry of TLS services and of expiries you list (docs/plugins/certs.md).

Read-only: a TLS handshake to each configured ``host:port`` (optionally after SMTP or IMAP STARTTLS) reads the
certificate the server presents. That certificate is parsed, never trusted: the first handshake does not verify
anything and only yields the DER bytes (the expiry is read from them); a second handshake verifies the chain and the
name against the system trust store (or ``ca_file``) and only decides whether to report a chain problem. Nothing is
sent after the handshake. Plus a list of known expiries (a name and a date) for what ttywall cannot probe, and
optionally the cert-manager ``Certificate`` resources (``certificates.cert-manager.io/v1``) read from the
Kubernetes API with ``GET`` list requests only (never Secrets, never a write).
"""

from __future__ import annotations

import asyncio
import fnmatch
import ipaddress
import json
import os
import re
import ssl
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, draw_table,
                                     notice, read_capped)
import ttywall.plugins.kubernetes as K

MAX_PROBES = 100
MAX_KNOWN = 100
PARALLEL = 5
MAX_LINE = 1024
SCHEMES = {"tls": (443, None), "https": (443, None), "smtps": (465, None), "imaps": (993, None),
           "smtp": (25, "smtp"), "submission": (587, "smtp"), "imap": (143, "imap")}
CM_API = "/apis/cert-manager.io/v1"
NAMESPACE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_BODY = 16 * 1024 * 1024
CM_PAGE = 500
CM_PAGES = 20
RENEWAL_GRACE = 3600.0  # seconds past renewalTime before an unrenewed certificate is a renewal problem
NET_ERRORS = (ConnectionError, ValueError, OSError, asyncio.TimeoutError, ssl.SSLError, EOFError)


class ProbeError(Exception):
    """One target could not be read (the others are still shown)."""


def _clean(text: Any, limit: int = 80) -> str:
    """Text from a certificate or a server is untrusted: printable characters only, bounded."""
    return "".join(c for c in str(text) if c.isprintable()).strip()[:limit]


# ---- a minimal DER reader: just enough of X.509 to find the validity and the names ----------------------------------

def _tlv(buf: bytes, pos: int) -> tuple[int, int, int]:
    """``(tag, start of content, end of content)`` of the element at ``pos``."""
    if pos + 2 > len(buf):
        raise ValueError("truncated certificate")
    tag, n = buf[pos], buf[pos + 1]
    pos += 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or k > 4 or pos + k > len(buf):
            raise ValueError("bad length in certificate")
        n = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    if pos + n > len(buf):
        raise ValueError("truncated certificate")
    return tag, pos, pos + n


def _children(buf: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    out, pos = [], start
    while pos < end:
        tag, s, e = _tlv(buf, pos)
        out.append((tag, s, e))
        pos = e
    return out


def _time(buf: bytes, el: tuple[int, int, int]) -> float:
    tag, s, e = el
    text = buf[s:e].decode("ascii", "replace")
    if tag == 0x17:     # UTCTime YYMMDDHHMMSSZ: 00-49 is 20xx, 50-99 is 19xx (RFC 5280)
        m = re.fullmatch(r"(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)Z", text)
        if m:
            yy = int(m[1])
            parts = [2000 + yy if yy < 50 else 1900 + yy, *map(int, m.groups()[1:])]
    elif tag == 0x18:   # GeneralizedTime YYYYMMDDHHMMSSZ
        m = re.fullmatch(r"(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)Z", text)
        if m:
            parts = [int(x) for x in m.groups()]
    else:
        m = None
    if not m:
        raise ValueError("unreadable validity time in certificate")
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


_CN = bytes.fromhex("550403")  # the commonName attribute OID (id-at-commonName)


def _common_name(buf: bytes, name: tuple[int, int, int]) -> str:
    cn = ""
    for rdn in _children(buf, name[1], name[2]):
        for atv in _children(buf, rdn[1], rdn[2]):
            parts = _children(buf, atv[1], atv[2])
            if len(parts) == 2 and buf[parts[0][1]:parts[0][2]] == _CN:
                cn = buf[parts[1][1]:parts[1][2]].decode("utf-8", "replace")
    return _clean(cn, 60)


def parse_certificate(der: bytes) -> dict[str, Any]:
    """``{not_before, not_after, subject, issuer}`` (times as epoch seconds, names as common names) of a DER
    certificate. Raises ``ValueError`` for anything that is not one."""
    try:
        _t, s, e = _tlv(der, 0)
        _t, ts, te = _tlv(der, s)               # tbsCertificate
        kids = _children(der, ts, te)
        if kids and kids[0][0] == 0xA0:         # explicit version
            kids = kids[1:]
        # serial, signature algorithm, issuer, validity, subject, ...
        _serial, _alg, issuer, validity, subject = kids[:5]
        times = _children(der, validity[1], validity[2])
        return {"not_before": _time(der, times[0]), "not_after": _time(der, times[1]),
                "subject": _common_name(der, subject), "issuer": _common_name(der, issuer)}
    except (IndexError, ValueError, OverflowError) as exc:
        raise ValueError("the server did not present a readable certificate") from exc


# ---- probing ----------------------------------------------------------------------------------------------------

class Target:
    def __init__(self, raw: str) -> None:
        text = str(raw).strip()
        if len(text) > 300 or not text:
            raise ValueError(f"not a host:port: {_clean(raw, 40)!r}")
        parsed = urlsplit(text if "://" in text else "tls://" + text)
        scheme = parsed.scheme.lower()
        if scheme not in SCHEMES:
            raise ValueError(f"unknown scheme {_clean(scheme, 20)!r} (use one of {', '.join(sorted(SCHEMES))})")
        try:
            host, port = parsed.hostname, parsed.port
        except ValueError:
            raise ValueError(f"not a host:port: {_clean(raw, 40)!r}") from None
        if not host or parsed.path not in ("", "/") or parsed.username or parsed.query:
            raise ValueError(f"not a host:port: {_clean(raw, 40)!r}")
        self.host = host
        self.default_port, self.starttls = SCHEMES[scheme]
        self.port = port or self.default_port
        try:
            addr = ipaddress.ip_address(host)
            self.sni = ""       # an address is not sent as SNI
        except ValueError:
            addr, self.sni = None, host
        self.name = f"[{host}]:{self.port}" if addr is not None and addr.version == 6 else f"{host}:{self.port}"


async def _line(reader: asyncio.StreamReader, timeout: float) -> bytes:
    data = await asyncio.wait_for(reader.readline(), timeout)
    if not data:
        raise ProbeError("the server closed the connection before STARTTLS")
    return data[:MAX_LINE]


async def _starttls(kind: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float) -> None:
    """The plain-text opening of SMTP or IMAP up to the point where the server says "go ahead"."""
    if kind == "smtp":
        if not (await _line(reader, timeout)).startswith(b"220"):
            raise ProbeError("the SMTP server did not greet with 220")
        writer.write(b"EHLO ttywall.invalid\r\n")
        offered = False
        while True:
            row = await _line(reader, timeout)
            if row[4:].strip().upper() == b"STARTTLS":
                offered = True
            if row[:3] != b"250":
                raise ProbeError("the SMTP server refused EHLO")
            if row[3:4] != b"-":
                break
        if not offered:
            raise ProbeError("the SMTP server does not offer STARTTLS")
        writer.write(b"STARTTLS\r\n")
        if not (await _line(reader, timeout)).startswith(b"220"):
            raise ProbeError("the SMTP server refused STARTTLS")
    else:
        if not (await _line(reader, timeout)).startswith(b"* OK"):
            raise ProbeError("the IMAP server did not greet with OK")
        writer.write(b"a1 STARTTLS\r\n")
        while True:
            row = await _line(reader, timeout)
            if row.startswith(b"a1 "):
                break
        if not row.startswith(b"a1 OK"):
            raise ProbeError("the IMAP server refused STARTTLS")
    await writer.drain()


async def handshake(t: Target, sslctx: ssl.SSLContext, timeout: float) -> bytes:
    """Connect, upgrade to TLS and return the server's leaf certificate as DER. Closes the connection at once."""
    async def go() -> bytes:
        if t.starttls is None:
            reader, writer = await asyncio.open_connection(t.host, t.port, ssl=sslctx, server_hostname=t.sni or "")
        else:
            reader, writer = await asyncio.open_connection(t.host, t.port)
            try:
                await _starttls(t.starttls, reader, writer, timeout)
                await writer.start_tls(sslctx, server_hostname=t.sni or "")
            except BaseException:
                writer.close()
                raise
        try:
            obj = writer.get_extra_info("ssl_object")
            der = obj.getpeercert(binary_form=True) if obj else None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ssl.SSLError):
                pass
        if not der:
            raise ProbeError("the server presented no certificate")
        return der
    return await asyncio.wait_for(go(), timeout * (2 if t.starttls else 1))


def _unverified() -> ssl.SSLContext:
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE   # only to read the certificate: nothing is sent over this connection
    return c


async def chain_problem(t: Target, ca_file: str | None, timeout: float) -> str:
    """Why the chain or the name does not verify, or ``""``. An expired certificate is not reported here (the
    expiry judges that)."""
    sc = ssl.create_default_context(cafile=ca_file or None)
    if not t.sni:
        sc.check_hostname = False   # a bare address: the chain is checked, a name match cannot be
    try:
        await handshake(t, sc, timeout)
    except ssl.SSLCertVerificationError as e:
        msg = _clean(getattr(e, "verify_message", "") or e.args[-1] if e.args else "", 60)
        return "" if "expired" in msg.lower() else (msg or "certificate does not verify")
    except NET_ERRORS + (ProbeError,):
        return ""       # the first handshake worked: a failure now is not a chain verdict
    return ""


def parse_when(text: Any) -> float:
    """A date ``YYYY-MM-DD`` (end of that day, UTC) or an ISO date-time."""
    s = str(text).strip()
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", s):
            d = date.fromisoformat(s)
            return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc).timestamp()
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"not a date: {_clean(text, 30)!r} (use YYYY-MM-DD)") from None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


class CertsPlugin(Plugin):
    api = 1
    name = "certs"
    title = "Certificate expiry"
    category = "security"
    summary = "Expiry and chain problems of the TLS certificates of your services, and expiries you list yourself."
    keywords = ("certificate", "tls", "ssl", "expiry", "x509", "starttls", "smtp", "imap", "https")
    default_interval = 3600.0
    secrets = {"token": "Bearer token (only with api_server; in a cluster the ServiceAccount token is used)",
               "kubeconfig_data": "Pasted kubeconfig (YAML; replaces the in-cluster default)"}
    secrets_multiline = ("kubeconfig_data",)
    context_secret = "kubeconfig_data"
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "probes": {"type": "array", "maxItems": MAX_PROBES, "title": "TLS services",
                       "description": "Services whose certificate to read: host, host:port or a scheme://host[:port] "
                                      "(https 443, smtps 465, imaps 993, submission 587 and smtp 25 and imap 143 "
                                      "with STARTTLS). Default port 443",
                       "items": {"type": "string", "maxLength": 300}, "x-ttywall": {"order": 1}},
            "known": {"type": "array", "maxItems": MAX_KNOWN, "title": "Known expiries",
                      "description": "Things with an expiry that cannot be probed: a client certificate, an API token",
                      "items": {"type": "object", "additionalProperties": False, "required": ["name", "expires"],
                                "properties": {
                                    "name": {"type": "string", "minLength": 1, "maxLength": 60, "title": "Name"},
                                    "expires": {"type": "string", "maxLength": 40, "title": "Expires",
                                                "description": "YYYY-MM-DD (the end of that day, UTC) or an ISO date-time"}}},
                      "x-ttywall": {"order": 2}},
            "warn_days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 14, "title": "Warn within",
                          "description": "Expiry within this many days is a warning", "x-ttywall": {"order": 3, "unit": "days"}},
            "crit_days": {"type": "integer", "minimum": 0, "maximum": 3650, "default": 3, "title": "Critical within",
                          "description": "Expiry within this many days (or already expired) is critical",
                          "x-ttywall": {"order": 4, "unit": "days"}},
            "check_chain": {"type": "boolean", "default": True, "title": "Warn on chain problems",
                            "description": "Verify the chain and the name against the system trust store (or the "
                                           "CA file) with a second handshake: self-signed, unknown issuer, wrong name",
                            "x-ttywall": {"order": 5}},
            "certmanager": {"type": "boolean", "default": False, "title": "Read cert-manager Certificates",
                            "description": "Also list the cert-manager Certificate resources from the Kubernetes API "
                                           "(Ready condition, notAfter, renewalTime). Needs read access to "
                                           "certificates.cert-manager.io (see docs/kubernetes.md)",
                            "x-ttywall": {"order": 6, "group": "cert-manager"}},
            "namespace": {"type": "string", "default": "", "maxLength": 63,
                          "pattern": "^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)?$", "title": "Namespace",
                          "description": "Only this namespace; empty: all namespaces",
                          "x-ttywall": {"order": 7, "group": "cert-manager"}},
            "ignore_certificates": {"type": "array", "maxItems": 100, "title": "Ignore Certificates",
                                    "description": "Patterns (* and ?) of namespace/name: not published",
                                    "items": {"type": "string", "maxLength": 200},
                                    "x-ttywall": {"order": 8, "group": "cert-manager"}},
            "kubeconfig": {"type": "string", "title": "Kubeconfig file",
                           "description": "Path of a kubeconfig file on the server; or paste one above",
                           "x-ttywall": {"order": 9, "group": "cert-manager"}},
            "context": {"type": "string", "title": "Kubeconfig context",
                        "description": "Of the pasted kubeconfig or the file; empty: its current-context",
                        "x-ttywall": {"order": 10, "group": "cert-manager"}},
            "api_server": {"type": "string", "format": "uri", "title": "API server URL",
                           "description": "https://host:6443; needs the token secret. Empty: in-cluster",
                           "x-ttywall": {"order": 11, "group": "cert-manager"}},
        },
    }

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        return K.kubeconfig_contexts(text)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        K.KubernetesPlugin.check_secret(name, text, config)

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        for i, raw in enumerate(options.get("probes") or []):
            try:
                Target(raw)
            except ValueError:
                return ["probes", i], "host-port"
        seen: set[str] = set()
        for i, k in enumerate(options.get("known") or []):
            try:
                parse_when(k.get("expires", ""))
            except ValueError:
                return ["known", i, "expires"], "date"
            name = _clean(k.get("name", ""), 60).lower()
            if not name:
                return ["known", i, "name"], "printable-name"
            if name in seen:
                return ["known", i, "name"], "unique-name"
            seen.add(name)
        if not options.get("probes") and not options.get("known") and not options.get("certmanager"):
            return ["probes"], "nothing-to-watch"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._tmp: list[str] = []

    # the Kubernetes connection is the one of the longhorn/kubernetes plugins (ServiceAccount, kubeconfig or token)
    def _endpoint(self, ctx: Context) -> K.Endpoint:
        cfg = ctx.config
        if cfg.get("kubeconfig"):
            return K.load_kubeconfig(str(cfg["kubeconfig"]), cfg.get("context"), self._tmp)
        pasted = ctx.secret("kubeconfig_data")
        if pasted:
            return K.parse_kubeconfig(pasted, cfg.get("context"), self._tmp, None)
        if cfg.get("api_server"):
            ctx.secret("token", required=True)
            return K.Endpoint(str(cfg["api_server"]).rstrip("/"), lambda: ctx.secret("token", required=True) or "",
                              cfg.get("ca_file"))
        host, port = os.environ.get("KUBERNETES_SERVICE_HOST"), os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        sa = K.SA_DIR
        if not host or not Path(sa, "token").exists():
            raise ValueError("not running in a cluster: paste a kubeconfig or set 'api_server' (+ token)")
        if ":" in host:
            host = f"[{host}]"
        # the ServiceAccount CA first: here ``ca_file`` is mostly the CA of the probed services (chain check)
        return K.Endpoint(f"https://{host}:{port}", lambda: Path(f"{sa}/token").read_text().strip(),
                          f"{sa}/ca.crt" if Path(sa, "ca.crt").exists() else cfg.get("ca_file"))

    def _cleanup(self) -> None:
        for d in self._tmp:
            for f in Path(d).glob("*"):
                f.unlink(missing_ok=True)
            Path(d).rmdir()
        self._tmp.clear()

    async def _list_certificates(self, ctx: Context) -> list[dict[str, Any]]:
        """All Certificate resources (one namespace or all), GET list requests only."""
        ns = str(ctx.config.get("namespace") or "")
        if ns and not NAMESPACE.match(ns):
            raise ValueError("invalid namespace")
        try:
            ep = self._endpoint(ctx)
            url = f"{ep.base}{CM_API}/" + (f"namespaces/{ns}/" if ns else "") + "certificates"
            session = ctx.http(**ep.http_options())
            out: list[dict[str, Any]] = []
            token = ""
            for _ in range(CM_PAGES):
                params = {"limit": str(CM_PAGE), **({"continue": token} if token else {})}
                async with session.get(url, params=params, headers={**ep.headers(), "Accept": "application/json"},
                                       allow_redirects=False) as r:
                    if r.status in (401, 403):
                        raise AuthError(f"certificates: HTTP {r.status} (check the ClusterRole for cert-manager.io)")
                    if r.status == 404:
                        raise ValueError("certificates: not found: is cert-manager (cert-manager.io/v1) installed?")
                    if r.status != 200:
                        raise ConnectionError(f"API server answered HTTP {r.status} for certificates")
                    raw = await read_capped(r, MAX_BODY, "the certificates list")
                try:
                    body = json.loads(raw)
                except ValueError:
                    raise ValueError("the API server answered non-JSON for certificates") from None
                items = body.get("items") if isinstance(body, dict) else None
                if not isinstance(items, list):
                    raise ValueError("unexpected certificates answer from the API server")
                out += [o for o in items if isinstance(o, dict)]
                token = str(((body.get("metadata") or {}).get("continue")) or "")
                if not token:
                    break
            return out
        finally:
            self._cleanup()

    def _judge_certificate(self, cr: Mapping[str, Any], now: float, warn_d: int, crit_d: int,
                           ) -> tuple[Item, list[Any]] | None:
        md, st = cr.get("metadata") or {}, cr.get("status") or {}
        name, ns = _clean(md.get("name") or "", 80), _clean(md.get("namespace") or "", 63)
        if not name:
            return None
        full = f"{ns}/{name}" if ns else name
        ready = next((c for c in st.get("conditions") or [] if isinstance(c, dict) and c.get("type") == "Ready"), {})
        ready_ok = str(ready.get("status")) == "True"
        reason = _clean(ready.get("reason") or "", 40)
        msg = _clean(ready.get("message") or "", 70)
        try:
            exp = parse_when(st["notAfter"]) if st.get("notAfter") else None
        except ValueError:
            exp = None
        try:
            renew = parse_when(st["renewalTime"]) if st.get("renewalTime") else None
        except ValueError:
            renew = None
        key, labels = f"certmanager/{full}", {"kind": "cert-manager", "issuer": _clean(
            ((cr.get("spec") or {}).get("issuerRef") or {}).get("name") or "", 60)}
        problems: list[str] = []
        if not ready_ok:
            problems.append("not ready" + (f": {reason}" if reason else "") + (f" ({msg})" if msg and not reason else ""))
        if exp is not None and renew is not None and now > renew + RENEWAL_GRACE and exp > now and ready_ok:
            problems.append("renewal overdue")
        problem = ", ".join(problems)
        if exp is None:
            # never issued yet (or no status): a warning only when cert-manager says it is not ready
            sev = Severity.WARN if not ready_ok else Severity.OK
            item = Item(key, full, sev, problem or "no certificate issued yet", labels=labels)
            return item, [full, "cert-manager", None, None, "warn" if sev is Severity.WARN else "ok", problem]
        return self._judge(key, full, "cert-manager", exp, now, warn_d, crit_d, problem, labels["issuer"], prefix="")

    @staticmethod
    def _targets(ctx: Context) -> list[Target]:
        out: list[Target] = []
        for raw in ctx.config.get("probes") or []:
            t = Target(raw)
            if all((t.host.lower(), t.port) != (o.host.lower(), o.port) for o in out):
                out.append(t)
        return out

    @staticmethod
    def _known(ctx: Context) -> list[tuple[str, float]]:
        out: list[tuple[str, float]] = []
        seen: set[str] = set()
        for k in ctx.config.get("known") or []:
            name = _clean(k["name"], 60)
            if name.lower() not in seen:    # one item per name (check_config refuses duplicates at save time)
                seen.add(name.lower())
                out.append((name, parse_when(k["expires"])))
        return out

    async def _one(self, ctx: Context, t: Target, sem: asyncio.Semaphore, timeout: float) -> tuple[dict[str, Any], str]:
        async with sem:
            try:
                der = await handshake(t, _unverified(), timeout)
            except ProbeError as e:
                raise ConnectionError(str(e)) from None
            except asyncio.TimeoutError:
                raise ConnectionError("timeout") from None
            except ssl.SSLError as e:
                raise ConnectionError(f"TLS handshake failed ({_clean(getattr(e, 'reason', '') or 'error', 40)})") from None
            except OSError as e:
                raise ConnectionError(f"cannot connect ({type(e).__name__})") from None
            cert = parse_certificate(der)
            problem = ""
            if ctx.config.get("check_chain", True):
                ca = ctx.config.get("ca_file")
                problem = await chain_problem(t, str(ca) if ca else None, timeout)
            return cert, problem

    async def poll(self, ctx: Context) -> Snapshot:
        targets, known = self._targets(ctx), self._known(ctx)
        cm = bool(ctx.config.get("certmanager"))
        if not targets and not known and not cm:
            raise ValueError("nothing to watch: add TLS services, known expiries or read cert-manager")
        now = self._now()
        warn_d, crit_d = int(ctx.config.get("warn_days", 14)), int(ctx.config.get("crit_days", 3))
        timeout = float(ctx.config.get("timeout") or 10)
        sem = asyncio.Semaphore(PARALLEL)
        results = await asyncio.gather(*(self._one(ctx, t, sem, timeout) for t in targets), return_exceptions=True)
        items: list[Item] = []
        rows: list[list[Any]] = []
        fails: list[str] = []
        for t, res in zip(targets, results):
            key = f"cert/{t.name}"
            if isinstance(res, (ConnectionError, ValueError)):
                fails.append(_clean(res, 80))
                items.append(Item(key, t.name, Severity.UNKNOWN, _clean(f"cannot read the certificate: {res}", 110),
                                  labels={"kind": "probe"}))
                rows.append([t.name, "probe", None, None, "unknown", ""])
                continue
            if isinstance(res, BaseException):
                raise res
            cert, problem = res
            item, row = self._judge(key, t.name, "probe", cert["not_after"], now, warn_d, crit_d, problem,
                                    cert["issuer"])
            items.append(item)
            rows.append(row)
        for name, when in known:
            item, row = self._judge(f"known/{name}", name, "known", when, now, warn_d, crit_d, "", "")
            items.append(item)
            rows.append(row)
        cm_failed = False
        if cm:
            try:
                crs = await self._list_certificates(ctx)
            except (AuthError, ConnectionError, ValueError, OSError, asyncio.TimeoutError) as e:
                if not targets and not known:
                    raise
                cm_failed = True
                fails.append(_clean(e, 80))
                items.append(Item("certmanager", "cert-manager", Severity.UNKNOWN,
                                  _clean(f"cannot read the Certificates: {e}", 110), labels={"kind": "cert-manager"}))
            else:
                ignore = [str(p) for p in ctx.config.get("ignore_certificates") or []]
                seen: set[str] = set()
                for cr in crs:
                    judged = self._judge_certificate(cr, now, warn_d, crit_d)
                    if judged is None or judged[0].key in seen:
                        continue
                    if any(fnmatch.fnmatchcase(judged[0].title, p) for p in ignore):
                        continue
                    seen.add(judged[0].key)
                    items.append(judged[0])
                    rows.append(judged[1])
        if targets and not known and not cm and len(fails) == len(targets):
            raise ConnectionError("no certificate could be read: " + fails[0])
        if targets and not known and cm and cm_failed and len(fails) == len(targets) + 1:
            raise ConnectionError("no certificate could be read: " + fails[0])
        rows.sort(key=lambda r: (r[3] is None, r[3] if r[3] is not None else 0, r[0]))
        return Snapshot(items=tuple(items), facts={"certs": rows, "total": len(rows), "warn_days": warn_d,
                                                   "crit_days": crit_d})

    @staticmethod
    def _judge(key: str, name: str, kind: str, exp: float, now: float, warn_d: int, crit_d: int, problem: str,
               issuer: str, prefix: str = "chain: ") -> tuple[Item, list[Any]]:
        days = int((exp - now) // 86400)
        when = datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%d")
        if exp <= now:
            sev, parts = Severity.CRIT, [f"expired {when}"]
        else:
            left = exp - now    # "within N days" compares the exact time left, not the rounded-down days
            sev = Severity.CRIT if left <= crit_d * 86400 else Severity.WARN if left <= warn_d * 86400 else Severity.OK
            parts = [f"expires {when} ({days}d)"]
        if problem:
            sev = max(sev, Severity.WARN)
            parts.append(f"{prefix}{problem}")
        state = {Severity.OK: "ok", Severity.WARN: "warn", Severity.CRIT: "crit"}[sev]
        item = Item(key, name, sev, ", ".join(parts), labels={"kind": kind, "issuer": issuer})
        return item, [name, kind, exp, days, state, problem]

    async def test(self, ctx: Context) -> str:
        targets, known = self._targets(ctx), self._known(ctx)
        sem = asyncio.Semaphore(PARALLEL)
        timeout = float(ctx.config.get("timeout") or 10)
        ok = 0
        for t in targets:
            await self._one(ctx, t, sem, timeout)   # raises with the reason for the first that fails
            ok += 1
        extra = ""
        if ctx.config.get("certmanager"):
            extra = f", {len(await self._list_certificates(ctx))} cert-manager Certificate(s)"
        return f"{ok} certificate(s) read, {len(known)} known expiry date(s){extra}"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (Column("NAME", 8, 10), Column("EXPIRES", 10, 5), Column("LEFT", 5, 9, "r"), Column("CHAIN", 5, 2))
_FG = {"ok": C_GREEN, "warn": C_YELLOW, "crit": C_RED}


class CertListWidget:
    """Table of the certificates, soonest expiry first. Options: ``max`` (rows), ``only_problems``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = str(o.get("only_problems", "")).lower() in ("1", "true", "yes", "on")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("certs")
        if not rows:
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            rows = [r for r in rows if r[4] != "ok"]
            if not rows:
                notice(canvas, view, "all certificates fine")
                return
        if self.max:
            rows = rows[: self.max]
        out = []
        for name, _kind, exp, days, state, problem in rows:
            fg = _FG.get(state, C_GREY)
            when = "-" if exp is None else datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%d")
            left = "-" if days is None else ("expired" if days < 0 else f"{days}d")
            out.append((Cell(name, C_WHITE), Cell(when, C_GREY), Cell(left, fg, state != "ok"),
                        Cell(problem, C_YELLOW if problem else C_DIM)))
        draw_table(canvas, COLUMNS, out)


CertsPlugin.widgets = {"list": CertListWidget, "problems": ProblemsWidget}
CertListWidget.size_hints = SizeHints((32, 6), (60, 12), None, "both")
