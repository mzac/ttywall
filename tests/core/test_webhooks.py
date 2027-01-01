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


# ---- #525: problems, resolved alerts clear, restart ------------------------------------------------------------------

AM_FIRING = {"status": "firing", "alerts": [{"labels": {"alertname": "NodeDown", "severity": "critical"},
                                              "annotations": {"summary": "node1 is down"}}]}
AM_RESOLVED = {"status": "resolved", "alerts": [{"labels": {"alertname": "NodeDown", "severity": "critical"}}]}


def _alert_doc():
    return {"secret_sha256": W.secret_hash("s3cret"), "rules": [
        {"name": "firing", "when": ['status == "firing"'], "for": "1h",
         "do": {"message": {"text": "{alerts[0].labels.alertname}", "severity": "crit", "key": "{alerts[0].labels.alertname}"},
                "problem": {"title": "{alerts[0].labels.alertname}: {alerts[0].annotations.summary}", "severity": "crit",
                            "key": "{alerts[0].labels.alertname}"}}},
        {"name": "resolved", "when": ['status == "resolved"'], "do": {"clear": "{alerts[0].labels.alertname}"}}]}


def test_problem_action_raises_and_resolved_payload_clears_message_and_problem():
    e = Env(_alert_doc())
    e.post(AM_FIRING)
    e.post(AM_FIRING)  # a repeat replaces the message and updates the item
    assert len(e.store.messages.to_doc()) == 1
    v = e.store.view(W.SOURCE_ID)
    assert [(i.key, i.title, i.severity.name) for i in v.items] == [("protect:NodeDown", "NodeDown: node1 is down", "CRIT")]
    assert any(p.source_id == W.SOURCE_ID for p in e.store.problems())
    e.post(AM_RESOLVED)
    assert e.store.messages.to_doc() == [] and not e.store.view(W.SOURCE_ID).items
    e.post(AM_RESOLVED)  # nothing left: not an error


def test_problem_ends_after_for_and_default_ttl():
    e = Env(_alert_doc())
    e.post(AM_FIRING)
    e.clock.advance(3601)
    e.hub.tick()
    assert not e.store.view(W.SOURCE_ID).items and e.hub._keys == {}
    d = _alert_doc()
    del d["rules"][0]["for"]
    d["rules"][0]["do"].pop("message")
    e2 = Env(d)
    e2.post(AM_FIRING)
    e2.clock.advance(W.PROBLEM_TTL - 5)
    e2.hub.tick()
    assert e2.store.view(W.SOURCE_ID).items
    e2.clock.advance(10)
    e2.hub.tick()
    assert not e2.store.view(W.SOURCE_ID).items


def test_clear_does_not_touch_another_hook():
    e = Env(_alert_doc())
    e.post(AM_FIRING)
    e.hub._keys["other:NodeDown"] = {}
    e.hub._end_key("other:NodeDown")
    assert e.store.view(W.SOURCE_ID).items


def test_bad_problem_and_clear_documents():
    for do in ({"problem": {"severity": "warn"}}, {"problem": {"title": "x", "severity": "bad"}}, {"clear": ""},
               {"clear": []}, {"message": {"text": "x", "key": ""}}):
        with pytest.raises(W.WebhookError):
            W.parse_rule("r", {"when": "a exists", "do": do}, lambda v: float(v or 0))


def test_builtin_source_survives_a_reload_of_the_scheduler_view():
    from ttywall.core.scheduler import BUILTIN_SOURCES

    assert W.SOURCE_ID in BUILTIN_SOURCES


class _Runtime:
    def __init__(self):
        self.doc = None

    def runtime_read(self):
        return self.doc

    def runtime_write(self, d):
        import json as _j
        self.doc = _j.loads(_j.dumps(d))


def _restart(e, rt):
    clock = e.clock
    store = Store(clock=clock, runtime=rt)
    ctrl = StoreController(store, None)
    hub = W.WebhookHub(store, ctrl, lambda: e.cfg, clock=clock)
    return store, hub


def test_pending_return_and_problem_survive_a_restart():
    rt = _Runtime()
    e = Env.__new__(Env)
    e.clock = FakeClock()
    e.store = Store(clock=e.clock, runtime=rt)
    e.ctrl = StoreController(e.store, None)
    doc = _hook_doc()
    doc["rules"].append(_alert_doc()["rules"][0])
    e.cfg = build_config({"displays": {"wall": {}}, "pages": {p: {"grid": {"cols": 12, "rows": 12}, "boxes": []} for p in ("main", "cam")},
                          "webhooks": {"protect": doc}})
    e.audit, e.metrics = [], Metrics()
    e.hub = W.WebhookHub(e.store, e.ctrl, lambda: e.cfg, audit=lambda *a: None, clock=e.clock)
    e.store.set_display_state("wall", page="main")
    e.post()
    e.post(AM_FIRING)
    assert e.page() == "cam"
    # restart: a new store and hub from the saved runtime state
    store2, hub2 = _restart(e, rt)
    assert store2.display_state("wall").get("page") == "cam"
    assert [p["property"] for p in hub2.pending()] == ["page"]
    assert [i.key for i in store2.view(W.SOURCE_ID).items] == ["protect:NodeDown"]
    assert len(store2.messages.to_doc()) == 1
    e.clock.advance(125)
    assert hub2.tick() == ["wall.page"]
    assert store2.display_state("wall").get("page") == "main"


def test_a_command_before_the_restart_still_wins_after_it():
    rt = _Runtime()
    clock = FakeClock()
    store = Store(clock=clock, runtime=rt)
    ctrl = StoreController(store, None)
    cfg = build_config({"displays": {"wall": {}}, "pages": {p: {"grid": {"cols": 12, "rows": 12}, "boxes": []} for p in ("main", "cam", "other")},
                        "webhooks": {"protect": _hook_doc()}})
    hub = W.WebhookHub(store, ctrl, lambda: cfg, clock=clock)
    store.set_display_state("wall", page="main")
    hub.receive("protect", "s3cret", json.dumps(PROTECT).encode(), ip="192.0.2.5")
    ctrl.set_page("wall", "other", by="MQTT command")
    store2 = Store(clock=clock, runtime=rt)
    hub2 = W.WebhookHub(store2, StoreController(store2, None), lambda: cfg, clock=clock)
    clock.advance(200)
    assert hub2.tick() == [] and store2.display_state("wall").get("page") == "other"


def test_presets_parse_and_the_alertmanager_one_clears():
    for name, p in W.PRESETS.items():
        for r in p["rules"]:
            W.parse_rule(name, r, lambda v: 3600.0 if v else 0.0)
    am = W.PRESETS["alertmanager"]["rules"]
    assert any("clear" in r["do"] for r in am)


def test_keyed_message_for_named_displays_is_cleared_on_each():
    d = _alert_doc()
    d["rules"][0]["displays"] = ["wall", "other"]
    d["rules"][0]["do"].pop("problem")
    e = Env(d)
    e.post(AM_FIRING)
    e.post(AM_FIRING)  # the repeat replaces both
    assert len(e.store.messages.to_doc()) == 2
    e.post(AM_RESOLVED)
    assert e.store.messages.to_doc() == [] and e.hub._keys == {}


def test_problem_refused_when_a_configured_source_owns_the_id():
    e = Env(_alert_doc())
    e.cfg = build_config({"displays": {"wall": {}}, "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": []}},
                          "plugins": [{"id": W.SOURCE_ID, "type": "clock"}],
                          "webhooks": {"protect": _alert_doc()}})
    e.post(AM_FIRING)
    assert W.SOURCE_ID not in e.store.source_ids()


def test_librenms_preset_alert_and_recovery_share_a_key():
    # #85: the alert and its recovery come with the same host and rule, so the recovery clears the message
    p = W.PRESETS["librenms"]
    e = Env({"secret_sha256": W.secret_hash("s3cret"), "rules": p["rules"]})
    e.post(p["sample"])
    assert [m["severity"] for m in e.store.messages.to_doc()] == ["crit"]
    e.post(dict(p["sample"], state=2))  # acknowledged: nothing changes
    e.post(dict(p["sample"], state=3, severity="warning"))  # worse/better: replaces the keyed message
    assert [m["severity"] for m in e.store.messages.to_doc()] == ["warn"]
    e.post(dict(p["sample"], state=0, severity="ok"))
    assert e.store.messages.to_doc() == []


def test_librenms_example_file_builds():
    import pathlib

    import yaml

    from ttywall.config import build_config

    doc = yaml.safe_load((pathlib.Path(__file__).parents[2] / "examples" / "librenms-webhook.yaml").read_text())
    assert doc["webhooks"]["librenms"]["rules"] == W.PRESETS["librenms"]["rules"]
    build_config(doc)


def test_counter_action_takes_a_number_and_nothing_else():
    from ttywall.core import boards as B

    doc = {"secret_sha256": W.secret_hash("s"), "rules": [
        {"when": "order exists", "do": {"counter": {"board": "shop/counter", "number": "{order}"}}},
        {"when": "next exists", "do": {"counter": {"board": "shop/counter", "action": "order"}}}]}
    e = Env(doc)
    eng = B.BoardEngine(e.clock)
    eng.configure("shop", B.parse_defs("shop", {"boards": [{"id": "counter", "kind": "counter"}]}))
    e.ctrl.boards = eng
    ready = eng.get("shop/counter").field_def("ready")
    e.post({"order": 47}, secret="s")
    assert eng.value(eng.get("shop/counter"), ready) == [["47"]]
    for bad in ("Alex", "", None):
        e.post({"order": bad}, secret="s")
    assert eng.value(eng.get("shop/counter"), ready) == [["47"]]       # never a name, and never "the next one"
    e.post({"next": True}, secret="s")
    assert eng.rows()[0]["fields"][0]["value"] == [["48"]]
    for do in ({"counter": "shop/counter"}, {"counter": {"board": "shop"}}, {"counter": {"board": "a/b", "action": "reset"}}):
        with pytest.raises(W.WebhookError):
            W.parse_rule("r", {"when": "x exists", "do": do}, lambda v: 0)
