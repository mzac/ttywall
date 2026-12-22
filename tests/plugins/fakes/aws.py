"""A fake AWS endpoint: CloudWatch DescribeAlarms (Query API, GET, XML) and Health DescribeEvents (JSON 1.1, POST).

It verifies the SigV4 signature itself (its own implementation, written from the specification) and records the
actions it was asked. Synthetic data only."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

ACCESS, SECRET = "AKIASYNTHETIC000001", "synthetic-aws-secret-key-0001"


def _enc(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="-_.~")


class FakeAws(FakeBase):
    def __init__(self, access: str = ACCESS, secret: str = SECRET, token: str | None = None) -> None:
        super().__init__()
        self.access, self.secret, self.token = access, secret, token
        self.alarms: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.actions: list[str] = []
        self.queries: list[dict[str, str]] = []
        self.health_bodies: list[dict[str, Any]] = []
        self.raw: tuple[int, str, str] | None = None  # (status, content type, body) for every request
        self.health_error: tuple[int, str, str] | None = None
        self.page = 100
        self.tags: dict[str, dict[str, str]] = {}  # alarm name -> tags
        self.tag_error: tuple[int, str] | None = None  # (status, code) for ListTagsForResource
        self.web_token = "synthetic.web-identity.token-1"
        self.role = "arn:aws:iam::123456789012:role/ttywall-read"
        self.sts_forms: list[dict[str, str]] = []
        self.sts_error: str | None = None
        self.sts_expires = "2036-01-01T00:00:00Z"
        self.issued: dict[str, tuple[str, str]] = {}  # temporary access key -> (secret, session token)
        self.signed_regions: list[str] = []

    def allowed(self, method: str, path: str) -> bool:  # GET for CloudWatch, the one read POST for Health
        return method in ("GET", "POST") and path == "/"

    # -- test controls --
    def alarm(self, name: str, state: str = "ALARM", reason: str = "Threshold Crossed", updated: str =
              "2026-12-21T10:00:00.000Z", actions: bool = True, composite: bool = False, namespace: str = "AWS/EC2",
              metric: str = "CPUUtilization", region: str = "eu-west-1") -> None:
        self.alarms.append({"name": name, "state": state, "reason": reason, "updated": updated, "actions": actions,
                            "composite": composite, "namespace": namespace, "metric": metric, "region": region})

    def clear_alarm(self, name: str) -> None:
        self.alarms = [a for a in self.alarms if a["name"] != name]

    def event(self, arn: str, service: str = "EC2", code: str = "AWS_EC2_OPERATIONAL_ISSUE", category: str = "issue",
              status: str = "open", region: str = "eu-west-1", start: float = 1797500000.0) -> None:
        self.events.append({"arn": arn, "service": service, "eventTypeCode": code, "eventTypeCategory": category,
                            "statusCode": status, "region": region, "startTime": start})

    # -- signature --
    def verify(self, request: web.Request, body: bytes) -> str | None:
        """None when the signature is right, else a reason."""
        auth = request.headers.get("Authorization", "")
        m = re.fullmatch(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/([^/]+)/aws4_request, "
                         r"SignedHeaders=([^,]+), Signature=([0-9a-f]{64})", auth)
        if not m:
            return "no signature"
        key, day, region, service, signed, sig = m.groups()
        secret, token = self.issued.get(key, (self.secret, self.token))
        if key != self.access and key not in self.issued:
            return "InvalidClientTokenId"
        names = signed.split(";")
        if "host" not in names or "x-amz-date" not in names:
            return "host and x-amz-date must be signed"
        if token is not None and request.headers.get("X-Amz-Security-Token") != token:
            return "ExpiredToken"
        if token is not None and "x-amz-security-token" not in names:
            return "token not signed"
        # Strict, like AWS: the raw query as sent must already be the canonical one (sorted, RFC 3986 encoded).
        raw_q = request.rel_url.raw_query_string
        query = "&".join(f"{_enc(k)}={_enc(v)}" for k, v in sorted(parse_qsl(raw_q, keep_blank_values=True)))
        if raw_q != query:
            return "SignatureDoesNotMatch"
        hdrs = "".join(f"{n}:{' '.join(request.headers.get(n, '').split())}\n" for n in names)
        canon = "\n".join([request.method, request.path, query, hdrs, signed, hashlib.sha256(body).hexdigest()])
        amz = request.headers.get("X-Amz-Date", "")
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, f"{day}/{region}/{service}/aws4_request",
                         hashlib.sha256(canon.encode()).hexdigest()])
        k = ("AWS4" + secret).encode()
        for part in (day, region, service, "aws4_request"):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        want = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        self.last_scope = (region, service)
        return None if hmac.compare_digest(want, sig) else "SignatureDoesNotMatch"

    def _xml_error(self, code: str, status: int = 403) -> web.Response:
        return web.Response(status=status, content_type="text/xml", text=(
            f'<ErrorResponse xmlns="http://monitoring.amazonaws.com/doc/2010-08-01/"><Error><Type>Sender</Type>'
            f"<Code>{code}</Code><Message>synthetic {code}</Message></Error><RequestId>r1</RequestId></ErrorResponse>"))

    def _sts(self, form: dict[str, str]) -> web.Response:
        self.sts_forms.append(form)
        self.actions.append(form.get("Action", ""))
        code = self.sts_error
        if form.get("WebIdentityToken") != self.web_token:
            code = code or "InvalidIdentityToken"
        if form.get("RoleArn") != self.role or form.get("Action") != "AssumeRoleWithWebIdentity":
            code = code or "AccessDenied"
        if code:
            return self._xml_error(code, 400)
        n = len(self.issued) + 1
        key, secret, token = f"ASIASYNTHETIC{n:07d}", f"synthetic-temp-secret-{n}", f"synthetic-temp-token-{n}"
        self.issued[key] = (secret, token)
        return web.Response(content_type="text/xml", text=(
            '<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            f"<AssumeRoleWithWebIdentityResult><Credentials><AccessKeyId>{key}</AccessKeyId>"
            f"<SecretAccessKey>{secret}</SecretAccessKey><SessionToken>{token}</SessionToken>"
            f"<Expiration>{self.sts_expires}</Expiration></Credentials></AssumeRoleWithWebIdentityResult>"
            "</AssumeRoleWithWebIdentityResponse>"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        if self.raw is not None:
            st, ct, text = self.raw
            return web.Response(status=st, content_type=ct, text=text)
        if request.method == "POST" and request.content_type == "application/x-www-form-urlencoded":
            return self._sts(dict(parse_qsl(body.decode(), keep_blank_values=True)))
        bad = self.verify(request, body)
        if request.method == "POST":
            target = request.headers.get("X-Amz-Target", "")
            self.actions.append(target)
            if bad:
                return web.json_response({"__type": f"com.amazon.coral.service#{bad if ' ' not in bad else 'IncompleteSignature'}",
                                          "message": "synthetic"}, status=403 if bad != "ExpiredToken" else 400)
            if target != "AWSHealth_20160804.DescribeEvents":
                return web.json_response({"__type": "UnknownOperationException"}, status=400)
            if self.health_error:
                st, typ, msg = self.health_error
                return web.json_response({"__type": typ, "message": msg}, status=st)
            doc = json.loads(body)
            self.health_bodies.append(doc)
            flt = doc.get("filter", {})
            rows = [e for e in self.events if e["statusCode"] in flt.get("eventStatusCodes", [e["statusCode"]])
                    and (not flt.get("regions") or e["region"] in flt["regions"])]
            start = int(doc.get("nextToken") or 0)
            page = rows[start:start + min(doc.get("maxResults", 100), self.page)]
            res: dict[str, Any] = {"events": page}
            if start + len(page) < len(rows):
                res["nextToken"] = str(start + len(page))
            return web.json_response(res, content_type="application/x-amz-json-1.1")
        q = dict(request.query)
        self.queries.append(q)
        self.actions.append(q.get("Action", ""))
        if bad:
            return self._xml_error(bad)
        region = self.last_scope[0]
        self.signed_regions.append(region)
        if q.get("Action") == "ListTagsForResource":
            if self.tag_error:
                return self._xml_error(self.tag_error[1], self.tag_error[0])
            tags = self.tags.get(q.get("ResourceARN", "").partition(":alarm:")[2], {})
            members = "".join(f"<member><Key>{escape(k)}</Key><Value>{escape(v)}</Value></member>"
                              for k, v in tags.items())
            return web.Response(content_type="text/xml", text=(
                f"<ListTagsForResourceResponse><ListTagsForResourceResult><Tags>{members}</Tags>"
                "</ListTagsForResourceResult></ListTagsForResourceResponse>"))
        if q.get("Action") != "DescribeAlarms":
            return self._xml_error("InvalidAction", 400)
        rows = [a for a in self.alarms if a["state"] == q.get("StateValue", a["state"])
                and a["region"] == region and a["name"].startswith(q.get("AlarmNamePrefix", ""))]
        start = int((q.get("NextToken") or "0").rpartition("=")[2])  # tokens look like base64: '+', '/', '='
        n = min(int(q.get("MaxRecords", 100)), self.page)
        page = rows[start:start + n]
        def member(a: dict[str, Any]) -> str:
            arn = f"arn:aws:cloudwatch:{a['region']}:123456789012:alarm:{a['name']}"
            return (f"<member><AlarmArn>{escape(arn)}</AlarmArn><AlarmName>{escape(a['name'])}</AlarmName><StateValue>{a['state']}</StateValue>"
                    f"<StateReason>{escape(a['reason'])}</StateReason>"
                    f"<StateUpdatedTimestamp>{a['updated']}</StateUpdatedTimestamp>"
                    f"<ActionsEnabled>{'true' if a['actions'] else 'false'}</ActionsEnabled>"
                    f"<Namespace>{a['namespace']}</Namespace><MetricName>{a['metric']}</MetricName></member>")
        met = "".join(member(a) for a in page if not a["composite"])
        comp = "".join(member(a) for a in page if a["composite"])
        nxt = f"<NextToken>t+k/n=={start + len(page)}</NextToken>" if start + len(page) < len(rows) else ""
        return web.Response(content_type="text/xml", text=(
            '<DescribeAlarmsResponse xmlns="http://monitoring.amazonaws.com/doc/2010-08-01/"><DescribeAlarmsResult>'
            f"<CompositeAlarms>{comp}</CompositeAlarms><MetricAlarms>{met}</MetricAlarms>{nxt}"
            "</DescribeAlarmsResult><ResponseMetadata><RequestId>r1</RequestId></ResponseMetadata>"
            "</DescribeAlarmsResponse>"))
