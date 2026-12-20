"""#151: the condition language, the hub (secret, signature, address, limits, rules, cooldown, `for:`)."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from tests.conftest import FakeClock
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.control.metrics import Metrics
from ttywall.core import webhooks as W
from ttywall.core.state import Store

# a Protect-shaped body, synthetic ids
PROTECT = {"alarm": {"name": "Front door person", "triggers": [{"key": "person", "device": "AABBCCDDEEFF"},
                                                                {"key": "vehicle", "device": "112233445566"}]},
           "timestamp": 1767268800000}


@pytest.mark.parametrize("cond,body,want", [
    ('alarm.triggers[*].key == "person"', PROTECT, True),
    ('alarm.triggers[*].key == "animal"', PROTECT, False),
    ('alarm.triggers[*].key != "animal"', PROTECT, True),
    ('alarm.triggers[*].key != "person"', PROTECT, False),
    ('alarm.triggers[0].device in ["AABBCCDDEEFF", "x"]', PROTECT, True),
    ('alarm.triggers[1].device in ["AABBCCDDEEFF"]', PROTECT, False),
    ('alarm.triggers[*].device not in ["ZZ"]', PROTECT, True),
    ('alarm.name exists', PROTECT, True),
    ('alarm.nothing exists', PROTECT, False),
    ('alarm.nothing not exists', PROTECT, True),
    ('alarm.triggers[5].key == "person"', PROTECT, False),
    ('status == "firing"', {"status": "firing"}, True),
    ('status == "firing"', {"status": "resolved"}, False),
    ('heartbeat.status == 0', {"heartbeat": {"status": 0}}, True),
    ('heartbeat.status == 0', {"heartbeat": {"status": False}}, False),  # false is not 0
    ('heartbeat.status == 0', {"heartbeat": {"status": "0"}}, False),
    ('v > 3', {"v": 4}, True),
    ('v >= 4.5', {"v": 4}, False),
    ('v < 3', {"v": "2"}, False),  # ordering is for numbers only
    ('ok == true', {"ok": True}, True),
    ('x == null', {"x": None}, True),
    ('x == null', {}, False),
    ('["odd key"].a == 1', {"odd key": {"a": 1}}, True),
    ('a["b c"] == 1', {"a": {"b c": 1}}, True),
    ('a == "x"', {"a": {"b": 1}}, False),  # objects never equal a literal
    ('status=="firing"', {"status": "firing"}, True),  # symbol operators need no spaces
    ('v>=4', {"v": 4}, True),
    ('v!=4', {"v": 5}, True),
    ('a["x=y"]==1', {"a": {"x=y": 1}}, True),
])
def test_condition_table(cond, body, want):
    assert W.parse_condition(cond).test(body) is want


@pytest.mark.parametrize("bad", [
    "", "   ", "status", "status ==", "status = 1", "status == firing", "a..b == 1", "a[x] == 1", "a[ == 1",
    "1a == 1", 'a in "x"', "a in 5", "a < \"x\"", "a == [1]", "a exists 3", "a == {\"b\": 1}",
    "__import__('os').system('id')", "a == 1 and b == 2", "x" * 400 + " == 1", "a == " + '"' + "y" * 300 + '"',
    ".".join(["a"] * 20) + " == 1",
])
def test_condition_refusals(bad):
    with pytest.raises(W.WebhookError):
        W.parse_condition(bad)


def test_fill_is_sanitised_and_bounded():
    body = {"a": {"n": "Front\x1b[31m door\n" + "x" * 200}, "b": {"o": 1}}
    out = W.fill("Person at {a.n} / {missing.x} / {b} / {b.o}", body)
    assert "\x1b" not in out and "\n" not in out
    assert "/ ? /" in out and out.endswith("/ 1")
    assert len(out) < 200


def _hook_doc(secret="s3cret", **over):
    doc = {"secret_sha256": W.secret_hash(secret), "rules": [
        {"name": "person", "when": ['alarm.triggers[*].key == "person"', 'alarm.triggers[*].device in ["AABBCCDDEEFF"]'],
         "displays": ["wall"], "for": "2m", "cooldown": "30s", "do": {"page": "cam"}}]}
    doc.update(over)
    return doc


class Env:
    def __init__(self, doc=None, signing=None, extra_displays=("wall", "other")):
        self.clock = FakeClock()
        self.store = Store(clock=self.clock)
        self.ctrl = StoreController(self.store, None)
        self.cfg = build_config({"displays": {d: {} for d in extra_displays},
                                 "pages": {p: {"grid": {"cols": 12, "rows": 12}, "boxes": []} for p in ("main", "cam", "other")},
                                 "webhooks": {"protect": doc or _hook_doc()}})
        self.audit: list = []
        self.metrics = Metrics()
        self.hub = W.WebhookHub(self.store, self.ctrl, lambda: self.cfg, signing_secret=lambda h: signing,
                                audit=lambda *a: self.audit.append(a), metrics=self.metrics, clock=self.clock)

    def post(self, body=PROTECT, secret="s3cret", ip="192.0.2.5", sig=None, raw=None):
        return self.hub.receive("protect", secret, raw if raw is not None else json.dumps(body).encode(), ip=ip, signature=sig)

    def page(self):
        return self.store.display_state("wall").get("page")


def refused(fn, **kw):
    with pytest.raises(W.Refused) as ei:
        fn(**kw)
    return ei.value


def test_secret_wrong_unknown_and_disabled_look_the_same():
    e = Env()
    assert e.post()["matched"] == 1
    a = refused(e.post, secret="nope")
    b = e.hub
    c = pytest.raises(W.Refused, b.receive, "ghost", "s3cret", b"{}", ip="192.0.2.5").value
    assert (a.status, a.code, a.message) == (c.status, c.code, c.message) == (404, "not_found", "no such webhook")
    e2 = Env(_hook_doc(enabled=False))
    assert refused(e2.post).status == 404


def test_regenerated_secret_replaces_the_old_one():
    e = Env()
    new = W.new_secret()
    assert len(new) >= 30
    e.cfg = build_config({"displays": {"wall": {}}, "pages": {"cam": {"grid": {"cols": 12, "rows": 12}, "boxes": []}},
                          "webhooks": {"protect": _hook_doc(new)}})
    assert refused(e.post, secret="s3cret").status == 404
    assert e.post(secret=new)["ok"]


def test_secret_compare_is_constant_time():
    import inspect

    assert "compare_digest" in inspect.getsource(W.WebhookHub._receive)


def test_hmac_signature():
    e = Env(signing="key-1234")
    raw = json.dumps(PROTECT).encode()
    good = "sha256=" + hmac.new(b"key-1234", raw, hashlib.sha256).hexdigest()
    assert e.post(raw=raw, sig=good)["ok"]
    assert refused(e.post, raw=raw).code == "bad_signature"
    assert refused(e.post, raw=raw, sig="sha256=" + "0" * 64).status == 401
    assert refused(e.post, raw=raw + b" ", sig=good).status == 401  # another body
    assert e.post(raw=raw, sig=good[len("sha256="):])["ok"]  # the bare hex is taken too


def test_ip_allow_list():
    e = Env(_hook_doc(allow_ips=["192.0.2.0/24", "2001:db8::/32"]))
    assert e.post(ip="192.0.2.9")["ok"] and e.post(ip="2001:db8::1")["ok"]
    r = refused(e.post, ip="198.51.100.7")
    assert r.status == 403 and r.result == "forbidden_ip"
    assert refused(e.post, ip="-").status == 403


def test_size_and_json_limits():
    e = Env()
    assert refused(e.post, raw=b"{" + b" " * W.MAX_BODY + b"}").status == 413
    assert refused(e.post, raw=b"not json").code == "bad_json"
    assert refused(e.post, raw=b"[1]").code == "bad_json"
    assert refused(e.post, raw=b"\xff\xfe").code == "bad_json"


def test_rate_limit_per_hook_and_per_ip():
    e = Env(_hook_doc(rate=3))
    for i in range(3):
        e.post(ip=f"192.0.2.{i + 1}")
    r = refused(e.post, ip="192.0.2.50")
    assert r.status == 429 and r.retry and r.hook == "protect"
    e.clock.advance(61)
    assert e.post()["ok"]
    # a guesser from one address is stopped after a few wrong secrets, a good delivery from elsewhere still works
    e2 = Env()
    for _ in range(W.IP_FAIL_RATE):
        refused(e2.post, secret="guess", ip="198.51.100.9")
    assert refused(e2.post, secret="guess", ip="198.51.100.9").status == 429
    assert refused(e2.post, ip="198.51.100.9").status == 429
    assert e2.post(ip="192.0.2.5")["ok"]


def test_protect_page_returns_after_for():
    e = Env()
    e.store.set_display_state("wall", page="main")
    out = e.post()
    assert out == {"ok": True, "matched": 1}
    assert e.page() == "cam"
    prov = e.store.display_prov("wall")["page"]
    assert prov["by"] == "webhook protect"
    e.clock.advance(119)
    assert e.hub.tick() == [] and e.page() == "cam"
    e.clock.advance(2)
    assert e.hub.tick() == ["wall.page"]
    assert e.page() == "main"
    assert e.store.display_prov("wall")["page"]["by"] == "webhook protect ended"
    assert e.store.display_state("other").get("page") is None  # only the display of the rule


def test_a_command_in_between_wins():
    e = Env()
    e.store.set_display_state("wall", page="main")
    e.post()
    e.clock.advance(30)
    e.ctrl.set_page("wall", "other", by="MQTT command")
    e.clock.advance(200)
    assert e.hub.tick() == []
    assert e.page() == "other"


def test_cooldown_and_repeat_keeps_the_first_previous_page():
    e = Env()
    e.store.set_display_state("wall", page="main")
    e.post()
    e.clock.advance(10)
    e.post()  # inside the 30 s cooldown: matched, no action
    assert e.hub.deliveries["protect"][-1].result == "cooldown"
    e.clock.advance(25)  # 35 s since the first
    e.post()
    assert e.hub.deliveries["protect"][-1].result == "ok"
    e.clock.advance(130)
    e.hub.tick()
    assert e.page() == "main"  # not "cam": the page before the first trigger


def test_no_match_other_device_and_conditions_all_must_hold():
    e = Env()
    other = {"alarm": {"triggers": [{"key": "person", "device": "OTHER"}]}}
    assert e.post(other)["matched"] == 0 and e.page() is None
    assert e.hub.deliveries["protect"][-1].result == "no_match"
    assert e.post({"alarm": {"triggers": [{"key": "vehicle", "device": "AABBCCDDEEFF"}]}})["matched"] == 0


def test_audit_origin_and_no_body_anywhere():
    e = Env()
    secret_text = {"alarm": {"name": "SECRET-BODY-TEXT", "triggers": PROTECT["alarm"]["triggers"]}}
    e.post(secret_text, ip="192.0.2.77")
    (actor, action, target, ip), = e.audit
    assert (actor, action, ip) == ("webhook protect", "webhook_fire", "192.0.2.77")
    blob = json.dumps([e.audit, [d.public() for d in e.hub.deliveries["protect"]], e.hub.pending()])
    assert "SECRET-BODY-TEXT" not in blob and "s3cret" not in blob


def test_message_action_uses_only_sanitised_fields_and_ttl():
    doc = {"secret_sha256": W.secret_hash("s"), "rules": [
        {"when": 'status == "firing"', "for": "10m", "do": {"message": {"text": "{alerts[0].labels.alertname} down", "severity": "crit"}}}]}
    e = Env(doc)
    e.post({"status": "firing", "alerts": [{"labels": {"alertname": "Node\x1b[2JDown"}}]}, secret="s")
    (m,) = e.store.messages.active()
    assert m.severity == "crit" and "\x1b" not in m.text and m.text.endswith("down")
    assert m.by == "webhook protect" and m.origin == "webhook"
    assert 590 <= m.expires - m.created <= 610


def test_metrics_counter():
    e = Env()
    e.post()
    refused(e.post, secret="no")
    text = e.metrics.exposition()
    assert 'ttywall_webhook_deliveries_total{hook="protect",result="ok"} 1' in text
    assert 'ttywall_webhook_deliveries_total{hook="-",result="bad_secret"} 1' in text


def test_last_20_deliveries_kept():
    e = Env(_hook_doc(rate=600))
    for _ in range(30):
        e.post({"x": 1})
    assert len(e.hub.recent("protect")) == W.KEEP_DELIVERIES


def test_unknown_page_and_display_are_reported_not_fatal():
    doc = _hook_doc()
    doc["rules"][0]["displays"] = ["wall", "ghost"]
    doc["rules"][0]["do"] = {"page": "nope"}
    e = Env(doc)
    assert e.post()["matched"] == 1
    assert e.page() is None


def test_dry_run_commands_nothing():
    e = Env()
    out = e.hub.process(e.cfg.webhooks["protect"], PROTECT, run=False)
    assert out["matched"][0]["actions"] == ["would page"] and e.page() is None and not e.hub.deliveries


@pytest.mark.parametrize("doc,frag", [
    ({"rules": [{"when": "a ==", "do": {"page": "p"}}]}, "rules[0].when"),
    ({"rules": [{"when": "a == 1", "do": {"launch": "x"}}]}, "do"),
    ({"rules": [{"when": "a == 1", "do": {}}]}, "do"),
    ({"rules": [{"when": "a == 1", "do": {"page": "p"}, "for": "soon"}]}, "invalid duration"),
    ({"allow_ips": ["not-an-ip"], "rules": []}, "allow_ips"),
    ({"rules": [{"when": "a == 1", "do": {"message": {"text": "x", "severity": "huge"}}}]}, "severity"),
])
def test_config_refuses_bad_hooks(doc, frag):
    from ttywall.config import ConfigError

    with pytest.raises(ConfigError) as ei:
        build_config({"webhooks": {"h": doc}})
    assert frag in str(ei.value)


def test_presets_parse_and_match_their_samples():
    for name, p in W.PRESETS.items():
        hook = W.parse_hook(name, {"rules": p["rules"]}, __import__("ttywall.config", fromlist=["x"]).parse_duration)
        assert any(r.matches(p["sample"]) for r in hook.rules), name
