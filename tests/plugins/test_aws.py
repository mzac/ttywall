"""aws plugin against the fake AWS endpoint (synthetic data only; the fake verifies the SigV4 signature)."""

from __future__ import annotations

import json
import logging
import os

import jsonschema
import pytest

from tests.plugins.fakes.aws import ACCESS, SECRET, FakeAws
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._sigv4 import canonical_query, sign
from ttywall.plugins.aws import ALLOWED_ACTIONS, ALLOWED_TARGETS, STS_HOST, AwsPlugin, parse_rules
from ttywall.plugins.base import validate_options

NOW = 1797847200.0 + 3600
SECRETS = {"access_key_id": ACCESS, "secret_access_key": SECRET}


@pytest.fixture
async def aws():
    f = FakeAws()
    await f.start()
    yield f
    await f.stop()


def cfg(aws: FakeAws, **kw):
    return {"region": "eu-west-1", "endpoint": aws.url, "health_endpoint": aws.url, **kw}


async def poll(aws: FakeAws, secrets=None, **config):
    h = Harness(AwsPlugin(now=lambda: NOW), cfg(aws, **config), SECRETS if secrets is None else secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AwsPlugin.config_schema)
    validate_options(AwsPlugin, {"id": "a", "type": "aws", "region": "eu-west-1", "access_key_id_env": "K",
                                "secret_access_key_file": "/run/secrets/k", "health": True,
                                "alarm_severity": ["prod-*=crit"], "insufficient_data": "unknown"})
    for bad in ({"id": "a", "type": "aws"}, {"id": "a", "type": "aws", "region": "x"},
                {"id": "a", "type": "aws", "region": "eu-west-1", "secret_access_key": "clear"},
                {"id": "a", "type": "aws", "region": "eu-west-1", "insufficient_data": "crit"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AwsPlugin, bad)
    assert AwsPlugin.api == 1 and set(AwsPlugin.secrets) == {"access_key_id", "secret_access_key", "session_token"}


def test_sigv4_matches_the_published_get_vanilla_style_vector():
    # AWS's documented GET example (iam ListUsers, "AKIDEXAMPLE", 2015-08-30): the signature is a fixed value.
    from datetime import datetime, timezone
    h = sign("GET", "https://iam.amazonaws.com/", {"Action": "ListUsers", "Version": "2010-05-08"}, b"",
             region="us-east-1", service="iam", access_key="AKIDEXAMPLE",
             secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", headers={"Content-Type":
             "application/x-www-form-urlencoded; charset=utf-8"}, when=datetime(2015, 8, 30, 12, 36, tzinfo=timezone.utc))
    assert h["Authorization"].endswith("Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7")
    assert canonical_query({"b": "a b", "a": "~x/y"}) == "a=~x%2Fy&b=a%20b"
    # aws-sig-v4-test-suite: get-vanilla and get-vanilla-query-order-key-case (service "service", host example)
    for q, want in (({}, "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"),
                    ({"Param2": "value2", "Param1": "value1"},
                     "b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500")):
        h = sign("GET", "https://example.amazonaws.com/", q, b"", region="us-east-1", service="service",
                 access_key="AKIDEXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
                 when=datetime(2015, 8, 30, 12, 36, tzinfo=timezone.utc))
        assert h["Authorization"].endswith("Signature=" + want)


def test_rules_are_parsed_and_checked():
    assert AwsPlugin.check_config({"alarm_severity": ["prod-*=crit"]}) is None
    assert AwsPlugin.check_config({"alarm_severity": ["prod-*=loud"]}) == (["alarm_severity"], "bad-entry")
    assert parse_rules(["Prod-*=crit", " ", "x=warn"]) == [("prod-*", Severity.CRIT), ("x", Severity.WARN)]
    for bad in (["nothing"], ["a=loud"], ["=crit"]):
        with pytest.raises(ValueError, match="alarm_severity"):
            parse_rules(bad)


def test_only_the_read_target_is_allowed():
    assert ALLOWED_TARGETS == {"AWSHealth_20160804.DescribeEvents"}


async def test_healthy_signed_and_read_only(aws):
    snap = await poll(aws, health=True)
    assert snap.items == () and snap.facts["alarms_alarm"] == 0 and snap.facts["health_open"] == 0
    assert aws.violations == [] and set(aws.actions) == {"DescribeAlarms", "AWSHealth_20160804.DescribeEvents"}
    assert aws.last_scope == ("us-east-1", "health")
    assert {m for m, _ in aws.requests} == {"GET", "POST"}


async def test_alarm_appears_and_clears_with_rules(aws):
    aws.alarm("prod-db-cpu", reason="Threshold Crossed: 1 datapoint [91.0] > 80", updated="2026-12-21T10:00:00.000Z")
    aws.alarm("dev-queue-depth")
    aws.alarm("batch-lowprio", actions=False, composite=True)
    aws.alarm("quiet", state="OK")
    snap = await poll(aws, alarm_severity=["batch-*=warn", "prod-*=crit"], alarm_default="info")
    k = by_key(snap)
    assert set(k) == {"alarm/prod-db-cpu", "alarm/dev-queue-depth", "alarm/batch-lowprio"}
    assert k["alarm/prod-db-cpu"].severity is Severity.CRIT and k["alarm/dev-queue-depth"].severity is Severity.INFO
    b = k["alarm/batch-lowprio"]
    assert b.severity is Severity.WARN and b.upstream_ack is True and b.labels["type"] == "CompositeAlarm"
    assert k["alarm/prod-db-cpu"].since == 1797847200.0
    assert "91.0" in k["alarm/prod-db-cpu"].detail and snap.facts["alarms_alarm"] == 3
    aws.clear_alarm("prod-db-cpu")
    assert "alarm/prod-db-cpu" not in by_key(await poll(aws))


async def test_insufficient_data_option(aws):
    aws.alarm("sparse", state="INSUFFICIENT_DATA")
    assert by_key(await poll(aws)) == {}
    snap = await poll(aws, insufficient_data="unknown")
    assert by_key(snap)["alarm/sparse"].severity is Severity.UNKNOWN and snap.facts["alarms_insufficient"] == 1


async def test_name_prefix_and_pagination(aws):
    aws.page = 2
    for n in range(5):
        aws.alarm(f"app-{n}")
    aws.alarm("other-1")
    snap = await poll(aws, name_prefix="app-")
    assert len(snap.items) == 5 and len([q for q in aws.queries if q.get("NextToken")]) == 2
    assert all(q["AlarmNamePrefix"] == "app-" for q in aws.queries)


async def test_query_is_sent_exactly_as_signed(aws):
    # yarl would turn %2F/%2A/%27 back into '/', '*', "'" and break the signature (the fake compares the raw query)
    aws.page = 1
    for n in range(3):
        aws.alarm(f"it's*app/{n}")
    snap = await poll(aws, name_prefix="it's*app/")
    assert len(snap.items) == 3 and aws.queries[-1]["NextToken"] == "t+k/n==2"


async def test_health_events_and_categories(aws):
    aws.event("arn:aws:health:eu-west-1::event/EC2/1", start=1797500000.0)
    aws.event("arn:aws:health:global::event/IAM/2", service="IAM", category="accountNotification", region="global",
              code="AWS_IAM_CHANGE")
    aws.event("arn:aws:health:eu-west-1::event/RDS/3", service="RDS", category="scheduledChange", status="upcoming")
    aws.event("arn:aws:health:eu-west-1::event/RDS/4", service="RDS", status="closed")
    snap = await poll(aws, alarms=False, health=True)
    k = by_key(snap)
    assert len(k) == 3 and snap.facts == {"health_open": 2, "health_upcoming": 1}
    ec2 = k["health/arn:aws:health:eu-west-1::event/EC2/1"]
    assert ec2.severity is Severity.WARN and ec2.since == 1797500000.0 and ec2.title == "EC2 (eu-west-1)"
    assert k["health/arn:aws:health:global::event/IAM/2"].severity is Severity.INFO
    snap = await poll(aws, alarms=False, health=True, health_regions=["global"],
                      health_severity={"accountNotification": "crit"})
    assert [i.severity for i in snap.items] == [Severity.CRIT]
    assert aws.health_bodies[-1]["filter"]["regions"] == ["global"]
    assert aws.violations == []


async def test_health_without_support_plan_says_so(aws):
    aws.health_error = (400, "SubscriptionRequiredException", "need support")
    with pytest.raises(ValueError, match="support plan"):
        await poll(aws, alarms=False, health=True)


async def test_session_token_is_signed(aws):
    aws.token = "synthetic-session-token-1"
    aws.alarm("a1")
    with pytest.raises(AuthError):
        await poll(aws)
    snap = await poll(aws, secrets={**SECRETS, "session_token": aws.token})
    assert "alarm/a1" in by_key(snap)


async def test_wrong_credentials_are_auth_errors_without_the_secret(aws, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(aws, secrets={"access_key_id": ACCESS, "secret_access_key": "wrong-marker-secret-9999"})
    assert "wrong-marker-secret-9999" not in str(e.value) + caplog.text
    with pytest.raises(AuthError):
        await poll(aws, secrets={"access_key_id": "AKIAOTHER", "secret_access_key": SECRET})
    with pytest.raises(AuthError):
        await poll(aws, alarms=False, health=True, secrets={"access_key_id": ACCESS, "secret_access_key": "wrong"})


async def test_scheduler_shows_auth_failed(aws):
    c = {"id": "aws1", "type": "aws", "region": "eu-west-1", "endpoint": aws.url,
         "access_key_id_env": "AWS_T_K", "secret_access_key_env": "AWS_T_S"}
    async with scheduled(Clock(), c, {"AWS_T_K": ACCESS, "AWS_T_S": "wrong-marker-secret-9999"}) as store:
        await wait_state(store, "aws1", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(aws):
    url = aws.url
    await aws.stop()
    c = {"id": "aws1", "type": "aws", "region": "eu-west-1", "endpoint": url,
         "access_key_id_env": "AWS_T_K", "secret_access_key_env": "AWS_T_S"}
    async with scheduled(Clock(), c, {"AWS_T_K": ACCESS, "AWS_T_S": SECRET}) as store:
        await wait_state(store, "aws1", SourceState.FAILED)
        assert not store.view("aws1").items


async def test_malformed_answers_raise_nothing_invented(aws):
    for raw in ((200, "text/xml", "<html>oops</html>"), (200, "text/xml", "not xml"),
                (200, "text/xml", "<Other/>"),
                (200, "text/xml", '<!DOCTYPE x [<!ENTITY a "b">]><DescribeAlarmsResponse/>'),
                (200, "text/xml", "<R><DescribeAlarmsResult><MetricAlarms><member><StateValue>ALARM</StateValue>"
                                  "</member></MetricAlarms></DescribeAlarmsResult></R>")):
        aws.raw = raw
        with pytest.raises(ValueError):
            await poll(aws)
    for raw in ("<html>", "[1]", "{}", '{"events": [{"service": "EC2"}]}'):
        aws.raw = (200, "application/json", raw)
        with pytest.raises(ValueError):
            await poll(aws, alarms=False, health=True)
    aws.raw = (503, "text/xml", "<ErrorResponse><Error><Code>ServiceUnavailable</Code></Error></ErrorResponse>")
    with pytest.raises(ConnectionError, match="503"):
        await poll(aws)
    aws.raw = (502, "text/html", "Bad Gateway")  # a proxy's page: the status, not 'not XML'
    with pytest.raises(ConnectionError, match="502"):
        await poll(aws)
    aws.raw = (403, "text/html", "Forbidden")
    with pytest.raises(AuthError):
        await poll(aws, alarms=False, health=True)


async def test_only_reads_and_secret_never_leaks(aws, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-aws-4242"
    aws.secret = marker
    aws.alarm("prod-1")
    aws.event("arn:aws:health:eu-west-1::event/EC2/1")
    snap = await poll(aws, health=True, secrets={"access_key_id": ACCESS, "secret_access_key": marker})
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and aws.violations == []
    assert all(m == "GET" or t == "AWSHealth_20160804.DescribeEvents"
               for (m, _), t in zip(aws.requests, aws.actions))
    assert not any(a for a in aws.actions if a.startswith(("Put", "Set", "Delete", "Enable", "Disable")))


async def test_test_method(aws):
    h = Harness(AwsPlugin(), cfg(aws, health=True), SECRETS)
    try:
        assert await h.plugin.test(h.ctx) == "connected; CloudWatch and Health (eu-west-1)"
    finally:
        await h.sessions.close()


async def test_untrusted_text_is_capped(aws):
    aws.alarm("x", reason="<b>red</b> & " + "y" * 500)
    assert len(by_key(await poll(aws))["alarm/x"].detail) <= 120


# ---- several regions --------------------------------------------------------------------------------------------


async def test_several_regions(aws):
    aws.alarm("cpu")
    aws.alarm("cpu", region="us-west-2")
    aws.alarm("disk", region="us-west-2")
    aws.alarm("elsewhere", region="ap-south-1")
    snap = await poll(aws, extra_regions=["us-west-2", "eu-west-1"], alarm_severity=["disk=warn"])
    k = by_key(snap)
    assert set(k) == {"alarm/eu-west-1/cpu", "alarm/us-west-2/cpu", "alarm/us-west-2/disk"}
    assert k["alarm/us-west-2/cpu"].title == "cpu (us-west-2)" and k["alarm/us-west-2/disk"].severity is Severity.WARN
    assert snap.facts["alarms_alarm"] == 3 and aws.signed_regions == ["eu-west-1", "us-west-2"]
    assert aws.violations == []


async def test_region_in_the_endpoint_and_one_failing_region_fails_the_poll(aws):
    p = AwsPlugin()
    h = Harness(p, {"region": "eu-west-1"}, SECRETS)
    assert p._cw_url(h.ctx, "us-west-2") == "https://monitoring.us-west-2.amazonaws.com/"
    await h.sessions.close()
    assert p._cw_url(Harness(p, {"region": "x", "endpoint": "https://vpce.{region}.example.com"}).ctx,
                     "eu-west-1") == "https://vpce.eu-west-1.example.com/"
    aws.raw = (503, "text/html", "no")
    with pytest.raises(ConnectionError, match="DescribeAlarms in eu-west-1"):
        await poll(aws, extra_regions=["us-west-2"])


# ---- severity from tags ----------------------------------------------------------------------------------------


def tag_calls(aws):
    return aws.actions.count("ListTagsForResource")


async def test_severity_tag_is_off_by_default(aws):
    aws.alarm("a")
    aws.tags["a"] = {"severity": "info"}
    assert by_key(await poll(aws))["alarm/a"].severity is Severity.CRIT and tag_calls(aws) == 0


async def test_severity_from_a_tag_is_cached(aws):
    for n in ("tagged", "named", "other", "odd"):
        aws.alarm(n)
    aws.tags.update({"tagged": {"severity": "Warn"}, "named": {"severity": "info"}, "odd": {"severity": "loud"}})
    clock = [NOW]
    h = Harness(AwsPlugin(now=lambda: clock[0]),
                cfg(aws, severity_tag="severity", alarm_severity=["named=ok"]), SECRETS)
    try:
        k = by_key(await h.plugin.poll(h.ctx))
        assert [k[f"alarm/{n}"].severity for n in ("tagged", "named", "other", "odd")] == [
            Severity.WARN, Severity.OK, Severity.CRIT, Severity.CRIT]
        assert tag_calls(aws) == 3  # none for the alarm a name line decides
        aws.tags["tagged"] = {"severity": "info"}
        await h.plugin.poll(h.ctx)
        assert tag_calls(aws) == 3
        clock[0] += 601
        aws.tag_error = (400, "Throttling")
        k = by_key(await h.plugin.poll(h.ctx))
        assert k["alarm/tagged"].severity is Severity.WARN and tag_calls(aws) == 4  # last value, no more asking
        aws.tag_error = None
        assert by_key(await h.plugin.poll(h.ctx))["alarm/tagged"].severity is Severity.INFO
    finally:
        await h.sessions.close()
    assert aws.violations == []


async def test_severity_tag_lookups_are_limited_and_need_the_permission(aws, monkeypatch):
    monkeypatch.setattr("ttywall.plugins.aws.TAG_LOOKUPS", 2)
    for n in range(3):
        aws.alarm(f"a{n}")
        aws.tags[f"a{n}"] = {"sev": "info"}
    snap = await poll(aws, severity_tag="sev")
    assert sorted(int(i.severity) for i in snap.items).count(int(Severity.CRIT)) == 1 and tag_calls(aws) == 2
    aws.tag_error = (403, "AccessDenied")
    with pytest.raises(AuthError, match="ListTagsForResource"):
        await poll(aws, severity_tag="sev")
    assert ALLOWED_ACTIONS == {"DescribeAlarms", "ListTagsForResource"}


# ---- web identity ----------------------------------------------------------------------------------------------


def wi(aws, tmp_path, token=None, **kw):
    f = tmp_path / "token"
    f.write_text((token or aws.web_token) + "\n")
    return {"sign_in": "web_identity", "role_arn": aws.role, "web_identity_path": str(f), "sts_endpoint": aws.url,
            **kw}


async def test_web_identity_signs_with_temporary_credentials(aws, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    aws.alarm("a1")
    clock = [NOW]
    aws.sts_expires = "2026-12-21T12:00:00Z"
    h = Harness(AwsPlugin(now=lambda: clock[0]), cfg(aws, health=True, **wi(aws, tmp_path)), {})
    try:
        snap = await h.plugin.poll(h.ctx)
        await h.plugin.poll(h.ctx)
        assert "alarm/a1" in by_key(snap) and len(aws.sts_forms) == 1  # cached
        assert aws.sts_forms[0]["WebIdentityToken"] == aws.web_token
        clock[0] = h.plugin._temp[3] - 200  # about to expire: new ones
        aws.sts_expires = "2026-12-21T14:00:00Z"
        await h.plugin.poll(h.ctx)
        assert len(aws.sts_forms) == 2
    finally:
        await h.sessions.close()
    assert aws.violations == []
    assert aws.web_token not in caplog.text and "synthetic-temp" not in caplog.text


async def test_web_identity_defaults_from_the_environment(aws, tmp_path, monkeypatch):
    c = wi(aws, tmp_path)
    monkeypatch.setenv("AWS_ROLE_ARN", c.pop("role_arn"))
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", c.pop("web_identity_path"))
    assert (await poll(aws, secrets={}, **c)).facts["alarms_alarm"] == 0


async def test_web_identity_errors(aws, tmp_path, monkeypatch):
    monkeypatch.delenv("AWS_ROLE_ARN", raising=False)
    monkeypatch.delenv("AWS_WEB_IDENTITY_TOKEN_FILE", raising=False)
    with pytest.raises(AuthError, match="role_arn"):
        await poll(aws, sign_in="web_identity")
    with pytest.raises(AuthError, match="cannot read"):
        await poll(aws, **{**wi(aws, tmp_path), "web_identity_path": str(tmp_path / "none")})
    with pytest.raises(AuthError, match="regular file"):
        await poll(aws, **{**wi(aws, tmp_path), "web_identity_path": str(tmp_path)})
    os.mkfifo(tmp_path / "pipe")  # must not hang
    with pytest.raises(AuthError, match="regular file"):
        await poll(aws, **{**wi(aws, tmp_path), "web_identity_path": str(tmp_path / "pipe")})
    # a file that is no token is never sent
    with pytest.raises(AuthError, match="JWT") as e:
        await poll(aws, **wi(aws, tmp_path, token="master-key-material"))
    assert "master-key-material" not in str(e.value) and aws.sts_forms == []
    with pytest.raises(AuthError, match="InvalidIdentityToken") as e:
        await poll(aws, **wi(aws, tmp_path, token="other.synthetic.token"))
    assert "other.synthetic.token" not in str(e.value)
    aws.sts_error = "IDPCommunicationError"
    with pytest.raises(ConnectionError):
        await poll(aws, **wi(aws, tmp_path))


async def test_web_configured_source_sends_the_token_only_to_aws(aws, tmp_path):
    h = Harness(AwsPlugin(), cfg(aws, **wi(aws, tmp_path)), {})
    h.ctx.origin = "ui"
    try:
        with pytest.raises(ValueError, match="sts_endpoint"):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert aws.requests == []
    for ok in ("sts.amazonaws.com", "sts.eu-west-1.amazonaws.com", "sts-fips.us-east-1.amazonaws.com",
               "sts.cn-north-1.amazonaws.com" + ".cn", "vpce-0abc-def.sts.eu-west-1.vpce.amazonaws.com"):
        assert STS_HOST.fullmatch(ok), ok
    for bad in ("example.com", "x.execute-api.eu-west-1.amazonaws.com", "sts.s3.example.com",
                "sts.eu-west-1.amazonaws.com.example.com"):
        assert not STS_HOST.fullmatch(bad), bad


# ---- widgets ---------------------------------------------------------------------------------------------------


async def _view(aws):
    aws.alarm("prod-db-cpu", reason="Threshold Crossed: 1 datapoint [91.0] > 80", updated="2026-12-21T10:00:00.000Z")
    aws.alarm("web-5xx-rate", reason="Threshold Crossed: 3 of 3 datapoints > 5")
    aws.alarm("batch-lag", actions=False)
    aws.event("arn:aws:health:eu-west-1::event/EC2/1", start=1797500000.0)
    aws.event("arn:aws:health:eu-west-1::event/RDS/3", service="RDS", code="AWS_RDS_MAINTENANCE_SCHEDULED",
              category="scheduledChange", status="upcoming")
    return view_of(await poll(aws, health=True, alarm_severity=["web-*=warn"]), now=NOW)


async def test_widget_golden_frames(aws):
    view = await _view(aws)
    for name in ("alarms", "health"):
        check_golden(f"aws_{name}", AwsPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(aws):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(await poll(aws)), view_of(await poll(aws, health=True)), await _view(aws)):
        for w in AwsPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_alarms_widget_says_when_alarms_are_off(aws):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX

    view = view_of(await poll(aws, alarms=False, health=True))
    text = render(AwsPlugin.widgets["alarms"]({}), view, 40, 8, LINUX)
    assert "alarms are off" in text
