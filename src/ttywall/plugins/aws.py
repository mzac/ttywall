"""aws plugin: CloudWatch alarms and AWS Health events (docs/plugins/aws.md).

Polling only. Read-only: CloudWatch is asked with ``GET`` and an action in ``ALLOWED_ACTIONS`` (the Query API:
``DescribeAlarms``, and ``ListTagsForResource`` with ``severity_tag``). AWS Health only has a JSON-RPC style API
where every call is a ``POST``; the plugin sends it only with the target in ``ALLOWED_TARGETS``
(``DescribeEvents``). Requests are signed with SigV4 (``_sigv4``, standard library); access keys are secrets and
never leave the process except as the signature.

With ``sign_in: web_identity`` the one other ``POST`` is STS ``AssumeRoleWithWebIdentity`` (it issues temporary
credentials and changes nothing). The token file's path is configuration, its content a secret: it goes to STS
only, is never logged, and temporary credentials stay in memory.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import stat
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, draw_table, fmt_age,
                                     notice, parse_iso, read_capped)
from ttywall.plugins._sigv4 import sign, signed_url

# The only Health calls this plugin ever sends (POST is how the API is defined; these only read).
ALLOWED_TARGETS = frozenset({"AWSHealth_20160804.DescribeEvents"})
# The only CloudWatch Query API actions, and the only STS action (no signature; it changes nothing in AWS).
ALLOWED_ACTIONS = frozenset({"DescribeAlarms", "ListTagsForResource"})
STS_ACTION = "AssumeRoleWithWebIdentity"
STS_AUTH_CODES = frozenset({"invalididentitytoken", "expiredtokenexception", "accessdenied", "idprejectedclaim",
                            "malformedpolicydocument", "validationerror"})
# Hosts a web-configured source may send its web identity token to (another one only from the bootstrap file):
# the real STS, global, regional, FIPS, China and VPC endpoints.
STS_HOST = re.compile(r"(sts(-fips)?(\.[a-z0-9-]+)?\.amazonaws\.com(\.cn)?"
                      r"|vpce-[a-z0-9-]+\.sts(\.[a-z0-9-]+)?\.vpce\.amazonaws\.com(\.cn)?)")
JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
MAX_TOKEN = 20000  # STS takes at most 20,000 characters
REFRESH_BEFORE = 300.0  # fetch new temporary credentials this long before they expire
TAG_TTL = 600.0
TAG_LOOKUPS = 100  # ListTagsForResource requests per poll at most
REGION_PATTERN = "^[a-z0-9-]{3,30}$"
MAX_BODY = 8 * 1024 * 1024
PAGE = 100
MAX_ALARMS = 500
MAX_EVENTS = 200
MAX_PAGES = 10
HEALTH_STATES = ("issue", "investigation", "scheduledChange", "accountNotification")
HEALTH_DEFAULTS = {"issue": "warn", "investigation": "warn", "scheduledChange": "info", "accountNotification": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
AUTH_CODES = frozenset({"invalidclienttokenid", "signaturedoesnotmatch", "expiredtoken", "unrecognizedclientexception",
                        "accessdenied", "accessdeniedexception", "missingauthenticationtoken", "invalidsignature",
                        "incompletesignature", "authfailure", "invalidaccesskeyid", "requestexpired"})


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _kids(el: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [c for c in el if _local(c.tag) == name]


def _text(el: ElementTree.Element, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _read_token(path: str) -> str:
    """The web identity token in ``path``. Only something shaped like a JWT is accepted, so the option cannot be
    used to send another file of the server anywhere."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)  # never hang on a FIFO
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise AuthError("the web identity token file is not a regular file")
            raw = os.read(fd, MAX_TOKEN + 2)
        finally:
            os.close(fd)
    except OSError as e:
        raise AuthError(f"cannot read the web identity token file: {e.strerror or type(e).__name__}") from None
    text = raw.decode("ascii", "replace").strip()
    if len(text) > MAX_TOKEN or not JWT.fullmatch(text):
        raise AuthError("the web identity token file does not hold a token (a JWT)")
    return text


def parse_rules(lines: Any) -> list[tuple[str, Severity]]:
    """'name-glob=severity' per line -> [(lower-case glob, Severity)], first match wins."""
    out: list[tuple[str, Severity]] = []
    for raw in lines or []:
        s = str(raw).strip()
        if not s:
            continue
        pat, sep, sev = s.rpartition("=")
        if not sep or not pat.strip() or sev.strip().lower() not in SEV_CHOICES:
            raise ValueError(f"alarm_severity line {s!r}: expected 'name-glob=ok|info|warn|crit'")
        out.append((pat.strip().lower(), Severity.parse(sev.strip().lower())))
    return out


class _Throttled(ConnectionError):
    pass


class AwsPlugin(Plugin):
    api = 1
    name = "aws"
    title = "AWS"
    category = "cloud"
    summary = "CloudWatch alarms and AWS Health events."
    keywords = ("cloudwatch", "amazon", "health", "alarms")
    default_interval = 60.0
    secrets = {"access_key_id": "Access key ID of an IAM user or role with the read-only policy of docs/plugins/aws.md",
               "secret_access_key": "Secret access key belonging to the access key ID",
               "session_token": "Session token, only for temporary credentials (STS)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["region"],
        "properties": {
            "region": {"type": "string", "pattern": REGION_PATTERN, "title": "Region",
                       "description": "Region whose CloudWatch alarms are read, e.g. eu-west-1",
                       "x-ttywall": {"order": 1}},
            "extra_regions": {"type": "array", "items": {"type": "string", "pattern": REGION_PATTERN}, "maxItems": 9,
                              "title": "More regions",
                              "description": "One per line: further regions whose alarms this source also reads",
                              "x-ttywall": {"order": 1}},
            "sign_in": {"enum": ["access_key", "web_identity"], "default": "access_key", "title": "Sign in with",
                        "description": "access_key = the access key secrets below; web_identity = a role assumed with "
                                       "a token file (EKS IRSA and other OIDC providers)",
                        "x-ttywall": {"order": 1}},
            "role_arn": {"type": "string", "pattern": "^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$",
                         "title": "Role ARN",
                         "description": "Role to assume with web_identity; empty: the environment variable "
                                        "AWS_ROLE_ARN", "x-ttywall": {"order": 1}},
            "web_identity_path": {"type": "string", "maxLength": 512, "title": "Web identity token file",
                                  "description": "Absolute path of the token file for web_identity; empty: the "
                                                 "environment variable AWS_WEB_IDENTITY_TOKEN_FILE",
                                  "x-ttywall": {"order": 1}},
            "alarms": {"type": "boolean", "default": True, "title": "CloudWatch alarms",
                       "description": "Read alarms in ALARM state (and optionally INSUFFICIENT_DATA)",
                       "x-ttywall": {"order": 2}},
            "alarm_severity": {"type": "array", "items": {"type": "string"}, "title": "Alarm severity by name",
                               "description": "One per line: 'name-glob=severity', first match wins (e.g. "
                                              "prod-*=crit, *-lowprio=warn). Others use the default below",
                               "x-ttywall": {"order": 3}},
            "alarm_default": {"enum": SEV_CHOICES, "default": "crit", "title": "Default alarm severity",
                              "description": "Severity of an alarm in ALARM state no line above matches",
                              "x-ttywall": {"order": 4}},
            "severity_tag": {"type": "string", "maxLength": 128, "title": "Severity tag",
                             "description": "Tag key of an alarm whose value (ok, info, warn, crit) is its severity "
                                            "when no name line matches; empty = off. Costs one more request per "
                                            "alarm and needs cloudwatch:ListTagsForResource",
                             "x-ttywall": {"order": 4}},
            "insufficient_data": {"enum": ["off", "unknown", "info", "warn"], "default": "off",
                                  "title": "INSUFFICIENT_DATA alarms",
                                  "description": "off = not shown; otherwise the severity they get",
                                  "x-ttywall": {"order": 5}},
            "name_prefix": {"type": "string", "title": "Alarm name prefix",
                            "description": "Only alarms whose name starts with this",
                            "x-ttywall": {"order": 6, "advanced": True}},
            "health": {"type": "boolean", "default": False, "title": "AWS Health events",
                       "description": "Open and upcoming events of this account (needs a Business, Enterprise On-Ramp "
                                      "or Enterprise support plan: AWS answers SubscriptionRequiredException otherwise)",
                       "x-ttywall": {"order": 7}},
            "health_regions": {"type": "array", "items": {"type": "string"}, "title": "Health regions",
                               "description": "Only events of these regions (use 'global' for global events); "
                                              "empty = all", "x-ttywall": {"order": 8, "advanced": True}},
            "health_severity": {"type": "object", "additionalProperties": False, "title": "Health severity",
                                "description": "What each AWS Health event category means here",
                                "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                               for k, d in HEALTH_DEFAULTS.items()},
                                "x-ttywall": {"order": 9, "advanced": True}},
            "health_region": {"type": "string", "pattern": REGION_PATTERN, "default": "us-east-1",
                              "title": "Health endpoint region",
                              "description": "us-east-1 (default) or us-east-2: where the global Health endpoint lives",
                              "x-ttywall": {"order": 10, "advanced": True}},
            "endpoint": {"type": "string", "format": "uri", "title": "CloudWatch endpoint",
                         "description": "Overrides https://monitoring.<region>.amazonaws.com (VPC endpoint, "
                                        "compatible server); {region} is replaced by the region",
                         "x-ttywall": {"order": 11, "advanced": True}},
            "health_endpoint": {"type": "string", "format": "uri", "title": "Health endpoint",
                                "description": "Overrides https://health.<health region>.amazonaws.com",
                                "x-ttywall": {"order": 12, "advanced": True}},
            "sts_endpoint": {"type": "string", "format": "uri", "title": "STS endpoint",
                             "description": "Overrides https://sts.<region>.amazonaws.com. Set in the web interface "
                                            "it must be an AWS STS host; any other only from the configuration file",
                             "x-ttywall": {"order": 13, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        try:
            parse_rules(options.get("alarm_severity"))
        except ValueError:
            return ["alarm_severity"], "bad-entry"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._temp: tuple[str, str, str, float] | None = None  # web identity: key, secret, token, expiry
        self._tags: dict[str, tuple[float, Severity | None]] = {}  # alarm ARN -> (read at, severity of its tag)

    # -- credentials ----------------------------------------------------------------------------------------

    async def _creds(self, ctx: Context) -> tuple[str, str, str | None]:
        if ctx.config.get("sign_in") != "web_identity":
            return (str(ctx.secret("access_key_id", required=True)),
                    str(ctx.secret("secret_access_key", required=True)), ctx.secret("session_token") or None)
        if self._temp is None or self._now() >= self._temp[3] - REFRESH_BEFORE:
            self._temp = await self._assume_role(ctx)
        return self._temp[:3]

    def _sts_url(self, ctx: Context) -> str:
        url = str(ctx.config.get("sts_endpoint") or f"https://sts.{ctx.config['region']}.amazonaws.com").rstrip("/") + "/"
        if ctx.origin != "file":
            u = urlsplit(url)
            if u.scheme != "https" or not STS_HOST.fullmatch(u.hostname or ""):
                raise ValueError("sts_endpoint: only an https AWS STS host can be set here; set any other in the "
                                 "configuration file")
        return url

    async def _assume_role(self, ctx: Context) -> tuple[str, str, str, float]:
        role = str(ctx.config.get("role_arn") or os.environ.get("AWS_ROLE_ARN") or "")
        path = str(ctx.config.get("web_identity_path") or os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE") or "")
        if not role or not path:
            raise AuthError("web_identity needs role_arn and web_identity_path (or AWS_ROLE_ARN and "
                            "AWS_WEB_IDENTITY_TOKEN_FILE)")
        url = self._sts_url(ctx)
        token = await asyncio.to_thread(_read_token, path)
        form = {"Action": STS_ACTION, "Version": "2011-06-15", "RoleArn": role, "RoleSessionName": "ttywall",
                "WebIdentityToken": token}
        # No redirect may carry the token elsewhere; a web-configured source cannot turn verification off. The
        # source has one shared session, created here because credentials come before the first signed request.
        http = ctx.http() if ctx.origin == "file" else ctx.http(verify=True)
        async with http.request("POST", url, data=urlencode(form).encode(), allow_redirects=False,
                                headers={"Content-Type": "application/x-www-form-urlencoded"}) as r:
            status, raw = r.status, await read_capped(r, MAX_BODY, f"the AWS answer to {STS_ACTION}")
        if status != 200 and not raw.lstrip().startswith(b"<"):
            raise self._fail(status, "", "", STS_ACTION)
        root = self._xml(raw, "STS")
        if status != 200:
            err = next((e for e in root.iter() if _local(e.tag) == "Error"), None)
            code = _text(err, "Code") if err is not None else ""
            if code.lower() in STS_AUTH_CODES:  # the message is left out: it may quote the token
                raise AuthError(f"AWS STS refused the web identity: {code}")
            raise self._fail(status, code, "", STS_ACTION)
        c = next((e for e in root.iter() if _local(e.tag) == "Credentials"), None)
        if c is None:
            raise ValueError("unexpected answer from AWS STS (no Credentials)")
        key, secret, session = _text(c, "AccessKeyId"), _text(c, "SecretAccessKey"), _text(c, "SessionToken")
        until = self._time(_text(c, "Expiration"))
        if not key or not secret or not session or until is None:
            raise ValueError("unexpected answer from AWS STS (incomplete credentials)")
        return key, secret, session, until

    # -- signed requests ------------------------------------------------------------------------------------

    async def _send(self, ctx: Context, method: str, url: str, query: Mapping[str, str], body: bytes,
                    headers: Mapping[str, str], region: str, service: str, what: str) -> tuple[int, bytes]:
        key, secret, token = await self._creds(ctx)
        hdr = sign(method, url, query, body, region=region, service=service, access_key=key, secret_key=secret,
                   session_token=token, headers=headers)
        full = signed_url(url, query)
        async with ctx.http().request(method, full, data=body or None, headers=hdr) as r:
            raw = await read_capped(r, MAX_BODY, f"the AWS answer to {what}")
            return r.status, raw

    @staticmethod
    def _fail(status: int, code: str, message: str, what: str) -> Exception:
        if status in (401, 403) or code.lower() in AUTH_CODES:
            return AuthError(f"AWS rejected the credentials for {what}: {code or status}")
        return ConnectionError(f"AWS answered HTTP {status} for {what}: {code} {message[:100]}".strip())

    # -- CloudWatch ------------------------------------------------------------------------------------------

    @staticmethod
    def _regions(ctx: Context) -> list[str]:
        return list(dict.fromkeys([str(ctx.config["region"]), *map(str, ctx.config.get("extra_regions") or [])]))

    def _cw_url(self, ctx: Context, region: str) -> str:
        url = str(ctx.config.get("endpoint") or "https://monitoring.{region}.amazonaws.com")
        return url.replace("{region}", region).rstrip("/") + "/"

    async def _cloudwatch(self, ctx: Context, region: str, q: Mapping[str, str], what: str) -> ElementTree.Element:
        """One signed GET of the Query API: the XML of a 200 answer, else the matching error."""
        if q["Action"] not in ALLOWED_ACTIONS:  # the read-only guarantee
            raise ValueError("CloudWatch action not allowed")
        status, raw = await self._send(ctx, "GET", self._cw_url(ctx, region), q, b"", {}, region, "monitoring", what)
        if status != 200 and not raw.lstrip().startswith(b"<"):  # a proxy's or load balancer's page
            raise self._fail(status, "", "", what)
        root = self._xml(raw)
        if status != 200:
            err = next((e for e in root.iter() if _local(e.tag) == "Error"), None)
            code, msg = (_text(err, "Code"), _text(err, "Message")) if err is not None else ("", "")
            if code.lower() in ("throttling", "throttlingexception"):
                raise _Throttled(f"AWS throttled {what}")
            if code.lower().startswith("resourcenotfound"):
                raise LookupError(what)
            raise self._fail(status, code, msg, what)
        return root

    async def _describe_alarms(self, ctx: Context, region: str, state: str,
                               limit: int) -> tuple[list[dict[str, Any]], bool]:
        out: list[dict[str, Any]] = []
        token = ""
        prefix = str(ctx.config.get("name_prefix") or "")
        for _ in range(MAX_PAGES):
            q = {"Action": "DescribeAlarms", "Version": "2010-08-01", "StateValue": state,
                 "MaxRecords": str(min(PAGE, limit)), "AlarmTypes.member.1": "MetricAlarm",
                 "AlarmTypes.member.2": "CompositeAlarm"}
            if token:
                q["NextToken"] = token
            if prefix:
                q["AlarmNamePrefix"] = prefix
            what = "DescribeAlarms" if len(self._regions(ctx)) == 1 else f"DescribeAlarms in {region}"
            root = await self._cloudwatch(ctx, region, q, what)
            result = next((e for e in root.iter() if _local(e.tag) == "DescribeAlarmsResult"), None)
            if result is None:
                raise ValueError("unexpected answer from CloudWatch (no DescribeAlarmsResult)")
            for kind in ("MetricAlarms", "CompositeAlarms"):
                for coll in _kids(result, kind):
                    for m in _kids(coll, "member"):
                        out.append({"kind": kind[:-1], "name": _text(m, "AlarmName"), "state": _text(m, "StateValue"),
                                    "reason": _text(m, "StateReason"), "updated": _text(m, "StateUpdatedTimestamp"),
                                    "actions": _text(m, "ActionsEnabled").lower() != "false",
                                    "namespace": _text(m, "Namespace"), "metric": _text(m, "MetricName"),
                                    "arn": _text(m, "AlarmArn")})
            token = _text(result, "NextToken")
            if not token or len(out) >= limit:
                break
        return out[:limit], bool(token) or len(out) > limit

    @staticmethod
    def _xml(raw: bytes, who: str = "CloudWatch") -> ElementTree.Element:
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():  # untrusted: no DTD, no entities
            raise ValueError(f"unexpected answer from {who} (DTD)")
        try:
            return ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            raise ValueError(f"{who} answered something that is not XML") from None

    # -- severity tags ---------------------------------------------------------------------------------------

    async def _tag_severity(self, ctx: Context, region: str, arn: str, budget: list[int]) -> Severity | None:
        """The severity the alarm's ``severity_tag`` names, or None. Read at most every ``TAG_TTL``; over the
        per-poll budget (or when AWS throttles) the last value is used until it can be read again."""
        key = str(ctx.config["severity_tag"])
        had = self._tags.get(arn)
        if (had and self._now() - had[0] < TAG_TTL) or not arn or budget[0] <= 0:
            return had[1] if had else None
        budget[0] -= 1
        q = {"Action": "ListTagsForResource", "Version": "2010-08-01", "ResourceARN": arn}
        sev: Severity | None = None
        try:
            root = await self._cloudwatch(ctx, region, q, "ListTagsForResource")
            tags = next((e for e in root.iter() if _local(e.tag) == "Tags"), None)
            if tags is None:
                raise ValueError("unexpected answer from CloudWatch (no Tags)")
            for m in _kids(tags, "member"):
                value = _text(m, "Value").lower()
                if _text(m, "Key") == key and value in SEV_CHOICES:
                    sev = Severity.parse(value)
        except _Throttled:
            budget[0] = 0
            return had[1] if had else None
        except LookupError:  # the alarm was deleted since it was listed
            pass
        self._tags[arn] = (self._now(), sev)
        return sev

    # -- Health ----------------------------------------------------------------------------------------------

    def _health_url(self, ctx: Context) -> str:
        r = str(ctx.config.get("health_region") or "us-east-1")
        return str(ctx.config.get("health_endpoint") or f"https://health.{r}.amazonaws.com").rstrip("/") + "/"

    async def _describe_events(self, ctx: Context) -> list[dict[str, Any]]:
        target = "AWSHealth_20160804.DescribeEvents"
        if target not in ALLOWED_TARGETS:  # the read-only guarantee
            raise ValueError("Health target not allowed")
        out: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            flt: dict[str, Any] = {"eventStatusCodes": ["open", "upcoming"]}
            regions = [str(r).strip() for r in ctx.config.get("health_regions") or [] if str(r).strip()]
            if regions:
                flt["regions"] = regions
            doc: dict[str, Any] = {"filter": flt, "maxResults": PAGE, "locale": "en"}
            if token:
                doc["nextToken"] = token
            hdr = {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": target}
            status, raw = await self._send(ctx, "POST", self._health_url(ctx), {}, json.dumps(doc).encode(), hdr,
                                           str(ctx.config.get("health_region") or "us-east-1"), "health",
                                           "DescribeEvents")
            try:
                res = json.loads(raw)
            except ValueError:
                if status != 200:  # a proxy's or load balancer's page
                    raise self._fail(status, "", "", "DescribeEvents") from None
                raise ValueError("AWS Health answered something that is not JSON") from None
            if not isinstance(res, dict):
                raise ValueError("unexpected answer from AWS Health")
            if status != 200:
                code = str(res.get("__type") or res.get("code") or "").rsplit("#", 1)[-1]
                msg = str(res.get("message") or res.get("Message") or "")
                if code == "SubscriptionRequiredException":
                    raise ValueError("AWS Health needs a Business, Enterprise On-Ramp or Enterprise support plan "
                                     "(SubscriptionRequiredException); turn the option health off")
                raise self._fail(status, code, msg, "DescribeEvents")
            events = res.get("events")
            if not isinstance(events, list):
                raise ValueError("unexpected answer from AWS Health (no events list)")
            out += [e for e in events if isinstance(e, dict)]
            tok = res.get("nextToken")
            token = tok if isinstance(tok, str) and tok else None
            if not token or len(out) >= MAX_EVENTS:
                break
        return out[:MAX_EVENTS]

    # -- poll ------------------------------------------------------------------------------------------------

    @staticmethod
    def _time(v: Any) -> float | None:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        dt = parse_iso(v) if v else None
        return dt.timestamp() if dt else None

    async def poll(self, ctx: Context) -> Snapshot:
        try:
            return await self._poll(ctx)
        except AuthError:
            self._temp = None  # ask STS again next time (the role or token may have changed)
            raise

    async def _poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        items: list[Item] = []
        facts: dict[str, Any] = {}
        if cfg.get("alarms", True):
            rules = parse_rules(cfg.get("alarm_severity"))
            default = Severity.parse(str(cfg.get("alarm_default") or "crit"))
            states = [("ALARM", 0)]
            ins = str(cfg.get("insufficient_data") or "off")
            if ins != "off":
                states.append(("INSUFFICIENT_DATA", 1))
            counts = {"ALARM": 0, "INSUFFICIENT_DATA": 0}
            truncated = False
            regions = self._regions(ctx)
            many = len(regions) > 1
            tagged = bool(ctx.config.get("severity_tag"))
            budget = [TAG_LOOKUPS]
            seen: set[str] = set()
            for region, (state, _) in ((r, s) for r in regions for s in states):
                rows, more = await self._describe_alarms(ctx, region, state, MAX_ALARMS)
                truncated = truncated or more
                for a in rows:
                    if not a["name"]:
                        raise ValueError("unexpected answer from CloudWatch (alarm without name)")
                    if a["state"] != state:  # changed between pages, or a server that ignores the filter
                        continue
                    counts[state] += 1
                    if state == "ALARM":
                        low = a["name"].lower()
                        sev = next((s for p, s in rules if fnmatch.fnmatchcase(low, p)), None)
                        if sev is None and tagged:
                            seen.add(a["arn"])
                            sev = await self._tag_severity(ctx, region, a["arn"], budget)
                        if sev is None:
                            sev = default
                    else:
                        sev = Severity.parse(ins)
                    t = self._time(a["updated"])
                    # with one region the key stays as before, so acks and rules keep matching
                    items.append(Item(f"alarm/{region}/{a['name']}" if many else f"alarm/{a['name']}",
                                      f"{a['name']} ({region})" if many else a["name"], sev,
                                      (a["reason"] or state)[:120], since=t, upstream_ack=not a["actions"],
                                      labels={"kind": "alarm", "state": state, "type": a["kind"], "region": region,
                                              **({"namespace": a["namespace"]} if a["namespace"] else {}),
                                              **({"metric": a["metric"]} if a["metric"] else {})}))
            self._tags = {k: v for k, v in self._tags.items() if k in seen}
            facts.update({"alarms_alarm": counts["ALARM"], "alarms_insufficient": counts["INSUFFICIENT_DATA"],
                          "alarms_truncated": truncated})
        if cfg.get("health"):
            sev_map = {**HEALTH_DEFAULTS, **(cfg.get("health_severity") or {})}
            n_open = n_up = 0
            for e in await self._describe_events(ctx):
                arn = str(e.get("arn") or "")
                if not arn:
                    raise ValueError("unexpected answer from AWS Health (event without arn)")
                cat = str(e.get("eventTypeCategory") or "issue")
                status = str(e.get("statusCode") or "open")
                n_up += status == "upcoming"
                n_open += status != "upcoming"
                svc = str(e.get("service") or "AWS")
                region = str(e.get("region") or "global")
                code = str(e.get("eventTypeCode") or "event")
                # AWS_EC2_OPERATIONAL_ISSUE -> "operational issue" (the service is already in the title)
                for pre in (f"AWS_{svc}_".upper(), "AWS_"):
                    if code.upper().startswith(pre) and len(code) > len(pre):
                        code = code[len(pre):]
                        break
                items.append(Item(f"health/{arn}", f"{svc} ({region})", Severity.parse(sev_map.get(cat, "warn")),
                                  code.replace("_", " ").lower()[:80], since=self._time(e.get("startTime")),
                                  labels={"kind": "health", "category": cat, "status": status, "service": svc,
                                          "region": region}))
            facts.update({"health_open": n_open, "health_upcoming": n_up})
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        parts = []
        regions = self._regions(ctx)
        if ctx.config.get("alarms", True):
            for region in regions:
                rows, _ = await self._describe_alarms(ctx, region, "ALARM", 1)
                if rows and ctx.config.get("severity_tag"):  # proves the extra permission
                    await self._tag_severity(ctx, region, rows[0]["arn"], [1])
            parts.append("CloudWatch")
        if ctx.config.get("health"):
            await self._describe_events(ctx)
            parts.append("Health")
        return f"connected; {' and '.join(parts) or 'nothing selected'} ({', '.join(regions)})"


# ---- widgets -------------------------------------------------------------------------------------------------------


def _sev_cell(i: Item) -> Cell:
    if i.upstream_ack:
        return Cell("OFF", C_DIM, False)
    if i.severity is Severity.CRIT:
        return Cell("CRIT", C_RED, True)
    if i.severity is Severity.WARN:
        return Cell("WARN", C_YELLOW, True)
    return Cell("INFO" if i.severity is Severity.INFO else "UNKN", C_GREY, False)


class AlarmsWidget:
    """CloudWatch alarms, worst first, then oldest. Alarms with actions disabled are dimmed. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if i.key.startswith("alarm/")),
                         key=lambda i: (i.upstream_ack, -int(i.severity), i.since or 0.0, i.key))
        if self.max:
            rows_in = rows_in[: self.max]
        if "alarms_alarm" not in view.facts:
            notice(canvas, view, "alarms are off" if view.facts else "no data")
            return
        if not rows_in:
            notice(canvas, view, "no alarms")
            return
        rows = [(_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY),
                 fmt_age(view.now - i.since) if i.since else "-") for i in rows_in]
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALARM", 8, 9), Column("REASON", 8, 4),
                            Column("AGE", 3, 7, "r")), rows)


class HealthWidget:
    """Open and upcoming AWS Health events: category, service, region, age."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = sorted((i for i in view.items if i.key.startswith("health/")),
                         key=lambda i: (-int(i.severity), i.since or 0.0, i.key))
        if self.max:
            rows_in = rows_in[: self.max]
        if "health_open" not in view.facts:
            notice(canvas, view, "health is off" if view.facts else "no data")
            return
        if not rows_in:
            notice(canvas, view, "no health events")
            return
        rows = []
        for i in rows_in:
            up = i.labels.get("status") == "upcoming"
            rows.append((_sev_cell(i), Cell(i.title, C_WHITE), Cell(("soon: " if up else "") + i.detail, C_GREY),
                         fmt_age(view.now - i.since) if i.since and not up else "-"))
        draw_table(canvas, (Column("SEV", 4, 10), Column("SERVICE", 8, 9), Column("EVENT", 8, 4),
                            Column("AGE", 3, 7, "r")), rows)


AwsPlugin.widgets = {"alarms": AlarmsWidget, "health": HealthWidget}

AlarmsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
HealthWidget.size_hints = SizeHints((32, 8), (80, 12), None, "both")
