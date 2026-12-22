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

    def allowed(self, method: str, path: str) -> bool:  # GET for CloudWatch, the one read POST for Health
        return method in ("GET", "POST") and path == "/"

    # -- test controls --
    def alarm(self, name: str, state: str = "ALARM", reason: str = "Threshold Crossed", updated: str =
              "2026-12-21T10:00:00.000Z", actions: bool = True, composite: bool = False, namespace: str = "AWS/EC2",
              metric: str = "CPUUtilization") -> None:
        self.alarms.append({"name": name, "state": state, "reason": reason, "updated": updated, "actions": actions,
                            "composite": composite, "namespace": namespace, "metric": metric})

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
        if key != self.access:
            return "InvalidClientTokenId"
        names = signed.split(";")
        if "host" not in names or "x-amz-date" not in names:
            return "host and x-amz-date must be signed"
        if self.token is not None and request.headers.get("X-Amz-Security-Token") != self.token:
            return "ExpiredToken"
        if self.token is not None and "x-amz-security-token" not in names:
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
        k = ("AWS4" + self.secret).encode()
        for part in (day, region, service, "aws4_request"):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        want = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        self.last_scope = (region, service)
        return None if hmac.compare_digest(want, sig) else "SignatureDoesNotMatch"

    def _xml_error(self, code: str, status: int = 403) -> web.Response:
        return web.Response(status=status, content_type="text/xml", text=(
            f'<ErrorResponse xmlns="http://monitoring.amazonaws.com/doc/2010-08-01/"><Error><Type>Sender</Type>'
            f"<Code>{code}</Code><Message>synthetic {code}</Message></Error><RequestId>r1</RequestId></ErrorResponse>"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        if self.raw is not None:
            st, ct, text = self.raw
            return web.Response(status=st, content_type=ct, text=text)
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
        if q.get("Action") != "DescribeAlarms":
            return self._xml_error("InvalidAction", 400)
        rows = [a for a in self.alarms if a["state"] == q.get("StateValue", a["state"])
                and a["name"].startswith(q.get("AlarmNamePrefix", ""))]
        start = int((q.get("NextToken") or "0").rpartition("=")[2])  # tokens look like base64: '+', '/', '='
        n = min(int(q.get("MaxRecords", 100)), self.page)
        page = rows[start:start + n]
        def member(a: dict[str, Any]) -> str:
            return (f"<member><AlarmName>{escape(a['name'])}</AlarmName><StateValue>{a['state']}</StateValue>"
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
