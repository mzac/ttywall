"""kubernetes plugin against the fake API server (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from base64 import b64encode

import jsonschema
import pytest

from tests.plugins.fakes.k8s import FakeK8s
from tests.plugins.harness import SIZES, T0, Harness, check_golden, render, view_of
from ttywall.plugins.base import validate_options
from ttywall.config import PluginConfig
from ttywall.core.httpclient import HttpSessions
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.plugin_api import AuthError
from ttywall.plugins import kubernetes as K
from ttywall.plugins.base import load_registry
from ttywall.plugins.kubernetes import KubernetesPlugin, cron_period
from ttywall.render.term import LINUX, LINUX_BLOCKS

K8S_SIZES = SIZES + (("160x45", 160, 45, (LINUX_BLOCKS,)),)
FLAT = {"group_by": "none"}  # column tests: no group rows between the header and the first node

TOKEN = "synthetic-sa-token-5678"


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def k8s():
    f = FakeK8s()
    f.url = await f.start()
    yield f
    await f.stop()


def mk(k8s: FakeK8s, clock: Clock | None = None, config: dict | None = None, **kw) -> Harness:
    # kubelet_stats is opt-in (nodes/proxy); the tests turn it on unless they test the default
    return Harness(KubernetesPlugin(now=clock or Clock()), {"api_server": k8s.url, "kubelet_stats": True, **(config or {})},
                   {"token": TOKEN}, **kw)


def sev(h: Harness, key: str):
    i = h.item(key)
    return None if i is None else i.severity


def pod(name, ns="apps", phase="Running", waiting=None, terminated=None, node="node2", created="2099-01-01T11:00:00Z"):
    cs = {"name": "app", "ready": waiting is None, "restartCount": 3 if waiting or terminated else 0,
          "state": {"waiting": {"reason": waiting}} if waiting else {"running": {}}}
    if terminated:
        cs["lastState"] = {"terminated": {"reason": "OOMKilled", "finishedAt": terminated}}
    return {"metadata": {"name": name, "namespace": ns, "creationTimestamp": created, "resourceVersion": "1"},
            "spec": {"nodeName": node},
            "status": {"phase": phase, "containerStatuses": [cs] if phase != "Pending" else [],
                       "conditions": [{"type": "PodScheduled", "status": "False" if phase == "Pending" else "True",
                                       "reason": "Unschedulable" if phase == "Pending" else "",
                                       "lastTransitionTime": created}]}}


# ---- units ----------------------------------------------------------------------------------------------


def test_cron_period():
    assert cron_period("0 3 * * *") == 86400
    assert cron_period("*/5 * * * *") == 300
    assert cron_period("@hourly") == 3600
    assert cron_period("0 3 * * 1") == 7 * 86400
    assert cron_period("15 2 1 * *") == 31 * 86400  # the longest gap between two runs
    assert cron_period("0 3 * * 1-5") == cron_period("0 3 * * MON-FRI") == 3 * 86400  # over the weekend
    assert cron_period("0 9,17 * * *") == 16 * 3600
    assert cron_period("0 0 1 JAN,JUL *") == 184 * 86400
    assert cron_period("@yearly") == 366 * 86400 and cron_period("0 0 29 2 *") is None
    assert cron_period("*/0 * * * *") is None
    assert cron_period("CRON_TZ=Etc/UTC 0 3 * * *") == 86400
    assert cron_period("nonsense") is None and cron_period("99 * * * *") is None


def test_schema_and_registration():
    assert "kubernetes" in load_registry().names()
    jsonschema.Draft202012Validator.check_schema(KubernetesPlugin.config_schema)
    validate_options(KubernetesPlugin, {"id": "k", "type": "kubernetes"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(KubernetesPlugin, {"id": "k", "type": "kubernetes", "token": "clear"})
    assert set(KubernetesPlugin.widgets) == {"nodes", "node_usage", "workloads", "summary", "problems", "pods_unhealthy",
                                             "top_pods", "pods_summary"}
    for name, factory in KubernetesPlugin.widgets.items():  # every option schema is valid and its widget builds
        if hasattr(factory, "options_schema"):
            jsonschema.Draft202012Validator.check_schema(factory.options_schema)
        assert factory.size_hints is not None, name
    assert set(KubernetesPlugin.secrets) == {"token", "kubeconfig_data"}


def test_slimming_drops_the_bulk():
    node = json.loads(K.Path(K.__file__).parent.parent.parent.parent.joinpath(
        "tests/plugins/fixtures/k8s_cluster.json").read_text())["nodes"][0]
    out = K.slim("nodes", node, "ttywall/maintenance")
    assert "images" not in json.dumps(out) and "managedFields" not in json.dumps(out)
    assert out["metadata"]["roles"] == ["control-plane"]


# ---- healthy cluster -------------------------------------------------------------------------------------


async def test_healthy_cluster_and_read_only(k8s):
    h = mk(k8s)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        f = h.last.facts
        assert f["nodes/total"] == 3 and f["nodes/ready"] == 3 and f["strip"] == "3/3"
        assert f["pods/running"] == 4 and f["pods/completed"] == 1
        assert f["workloads/total"] == 4 and f["workloads/degraded"] == 0
        assert f["node/node1/roles"] == "control-plane" and f["node/node2/status"] == "Ready"
        assert [i for i in h.last.items if i.severity >= Severity.WARN] == []
        # list then watch with bookmarks and a resource version, GET only, never secrets
        assert k8s.violations == [] and k8s.count("GET", "/nodes") >= 2
        watch = next(q for m, p, q in k8s.requests if q.get("watch") and p.endswith("/pods"))
        assert watch["allowWatchBookmarks"] == "true" and watch["resourceVersion"]
        assert not any("secrets" in p for _, p, _ in k8s.requests)
    finally:
        await h.stop()


# ---- induced problems --------------------------------------------------------------------------------------


async def test_pod_problem_appears_within_two_seconds_and_clears(k8s):
    h = mk(k8s)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        t0 = asyncio.get_running_loop().time()
        k8s.add("pods", pod("web-crash", waiting="CrashLoopBackOff"))
        await h.until(lambda: sev(h, "pod/apps/web-crash") is Severity.CRIT, timeout=2)
        assert asyncio.get_running_loop().time() - t0 < 2
        assert "CrashLoopBackOff" in h.item("pod/apps/web-crash").detail
        k8s.delete("pods", "apps", "web-crash")
        await h.until(lambda: h.item("pod/apps/web-crash") is None, timeout=2)
        for reason, want in (("ImagePullBackOff", Severity.WARN), ("ErrImagePull", Severity.WARN)):
            k8s.add("pods", pod("img", waiting=reason))
            await h.until(lambda: sev(h, "pod/apps/img") is want)
            k8s.delete("pods", "apps", "img")
            await h.until(lambda: h.item("pod/apps/img") is None)
        assert k8s.violations == []
    finally:
        await h.stop()


async def test_pending_and_oom_windows():
    k = FakeK8s()
    k.url = await k.start()
    clock = Clock()
    h = mk(k, clock)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        k.add("pods", pod("stuck", phase="Pending", created="2099-01-01T11:59:00Z"))
        k.add("pods", pod("hungry", terminated="2099-01-01T11:55:00Z"))
        await h.until(lambda: sev(h, "pod/apps/hungry") is None)  # clock is T0 = 2027: both far in the future
        clock.t = ts_of("2099-01-01T12:00:00Z")
        k.add("pods", pod("poke"))  # an event wakes the loop
        await h.until(lambda: sev(h, "pod/apps/hungry") is Severity.WARN)  # finished 5 min ago: inside 15 min
        assert sev(h, "pod/apps/stuck") is None  # pending only 1 min
        clock.t += 400
        k.delete("pods", "apps", "poke")
        await h.until(lambda: sev(h, "pod/apps/stuck") is Severity.WARN)
        assert "Pending" in h.item("pod/apps/stuck").detail and "Unschedulable" in h.item("pod/apps/stuck").detail
        clock.t += 600  # OOM is now 17 minutes old
        k.add("pods", pod("poke2"))
        await h.until(lambda: h.item("pod/apps/hungry") is None)
    finally:
        await h.stop()
        await k.stop()


def ts_of(s: str) -> float:
    return K.ts(s) or 0.0


async def test_node_notready_cordon_and_maintenance(k8s):
    h = mk(k8s, config={"maintenance_annotation": "example.com/maint"})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert sev(h, "node/node2") is Severity.OK

        def not_ready(o):
            for c in o["status"]["conditions"]:
                if c["type"] == "Ready":
                    c["status"], c["reason"] = "False", "KubeletNotReady"
        k8s.modify("nodes", None, "node2", not_ready)
        await h.until(lambda: sev(h, "node/node2") is Severity.CRIT)
        assert h.last.facts["nodes/ready"] == 2 and h.item("node/node2").detail == "NotReady: KubeletNotReady"
        # the deliberately-down node is not a problem: the configured annotation turns it into info
        k8s.modify("nodes", None, "node2", lambda o: o["metadata"].setdefault("annotations", {}).update({"example.com/maint": "true"}))
        await h.until(lambda: sev(h, "node/node2") is Severity.INFO)
        assert h.item("node/node2").detail.startswith("maintenance:")
        k8s.modify("nodes", None, "node2", lambda o: o["metadata"]["annotations"].update({"example.com/maint": "false"}))
        await h.until(lambda: sev(h, "node/node2") is Severity.CRIT)
        # back to ready, then cordoned (unexpectedly)
        k8s.modify("nodes", None, "node2", lambda o: [c.update(status="True") for c in o["status"]["conditions"] if c["type"] == "Ready"])
        await h.until(lambda: sev(h, "node/node2") is Severity.OK)
        k8s.modify("nodes", None, "node3", lambda o: o["spec"].update(unschedulable=True))
        await h.until(lambda: sev(h, "node/node3") is Severity.WARN)
        assert h.last.facts["node/node3/status"] == "Ready,SchedulingDisabled"
        k8s.modify("nodes", None, "node3", lambda o: o["status"]["conditions"].append({"type": "DiskPressure", "status": "True"}) or [c.update(status="True") for c in o["status"]["conditions"] if c["type"] == "DiskPressure"])
        await h.until(lambda: "DiskPressure" in (h.item("node/node3").detail or ""))
    finally:
        await h.stop()


async def test_workload_unavailable_grace_and_recovery():
    k = FakeK8s()
    k.url = await k.start()
    clock = Clock(ts_of("2099-01-01T12:00:00Z"))
    h = mk(k, clock)
    h.start()
    try:
        await h.until(lambda: h.snaps)

        def down(o):
            o["status"].update(readyReplicas=1, availableReplicas=1)
            o["status"]["conditions"][0].update(status="False", lastTransitionTime="2099-01-01T11:59:00Z")
        k.modify("deployments", "apps", "web", down)
        await h.until(lambda: h.last.facts["workloads/degraded"] == 1)
        assert h.item("workload/deployments/apps/web") is None  # 1 minute: inside the 5 minute grace
        clock.t += 300
        k.add("pods", pod("poke"))
        await h.until(lambda: sev(h, "workload/deployments/apps/web") is Severity.WARN)
        assert "1/2 ready" in h.item("workload/deployments/apps/web").detail
        k.modify("deployments", "apps", "web", lambda o: o["status"].update(readyReplicas=0))
        await h.until(lambda: sev(h, "workload/deployments/apps/web") is Severity.CRIT)
        k.modify("deployments", "apps", "web", lambda o: o["status"].update(readyReplicas=2))
        await h.until(lambda: h.item("workload/deployments/apps/web") is None)
        assert h.last.facts["workloads/degraded"] == 0
        # a workload under maintenance is info
        k.modify("deployments", "apps", "web", lambda o: (o["status"].update(readyReplicas=0), o["metadata"].setdefault("annotations", {}).update({"ttywall/maintenance": "yes"})))
        await h.until(lambda: sev(h, "workload/deployments/apps/web") is Severity.INFO)
    finally:
        await h.stop()
        await k.stop()


async def test_jobs_cronjobs_pvc_pdb_events():
    k = FakeK8s()
    k.url = await k.start()
    clock = Clock(ts_of("2099-01-02T12:00:00Z"))
    h = mk(k, clock, config={"poll_interval": 0.2})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        failed = {"metadata": {"name": "backup-0", "namespace": "apps", "creationTimestamp": "2098-11-30T03:00:00Z",
                               "ownerReferences": [{"kind": "CronJob", "name": "backup"}]},
                  "status": {"failed": 1, "conditions": [{"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded",
                                                         "lastTransitionTime": "2098-12-31T03:05:00Z"}]}}
        k.add("jobs", failed)  # older than the successful backup-1: not a problem
        k.add("jobs", {**failed, "metadata": {"name": "migrate", "namespace": "apps", "creationTimestamp": "2099-01-02T03:00:00Z"}})
        await h.until(lambda: sev(h, "job/apps/migrate") is Severity.WARN)
        assert h.item("job/apps/backup-0") is None
        # the cron job last succeeded a day ago: period 1d, 2 periods not over yet; then it is
        assert h.item("cronjob/apps/backup") is None
        clock.t = ts_of("2099-01-04T12:00:00Z")
        k.add("pods", pod("poke"))
        await h.until(lambda: sev(h, "cronjob/apps/backup") is Severity.WARN)
        k.modify("cronjobs", "apps", "backup", lambda o: o["spec"].update(suspend=True))
        await h.until(lambda: h.item("cronjob/apps/backup") is None)
        k.modify("pvcs", "apps", "data-db-0", lambda o: o["status"].update(phase="Lost"))
        await h.until(lambda: sev(h, "pvc/apps/data-db-0") is Severity.CRIT)
        k.modify("pdbs", "apps", "web", lambda o: o["status"].update(currentHealthy=0))
        await h.until(lambda: sev(h, "pdb/apps/web") is Severity.WARN)
        # Warning events are info and only recent ones count
        ev = {"metadata": {"name": "e1", "namespace": "apps", "creationTimestamp": "2099-01-04T11:55:00Z"},
              "type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container",
              "lastTimestamp": "2099-01-04T11:55:00Z", "involvedObject": {"kind": "Pod", "name": "web-1", "namespace": "apps"}}
        k.add("events", ev)
        await h.until(lambda: sev(h, "event/apps/e1") is Severity.INFO)
        assert "BackOff" in h.item("event/apps/e1").detail
        assert k.violations == []
    finally:
        await h.stop()
        await k.stop()


async def test_namespace_scope_and_exclusion(k8s):
    k8s.add("pods", pod("crash-a", ns="apps", waiting="CrashLoopBackOff"))
    k8s.add("pods", pod("crash-b", ns="kube-system", waiting="CrashLoopBackOff"))
    h = mk(k8s, config={"namespaces": ["apps"]})
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("pod/apps/crash-a"))
        assert h.item("pod/kube-system/crash-b") is None
        assert all("/namespaces/apps/" in p for m, p, _ in k8s.requests if "/pods" in p)
    finally:
        await h.stop()
    h2 = mk(k8s, config={"exclude_namespaces": ["apps"]})
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.item("pod/kube-system/crash-b"))
        assert h2.item("pod/apps/crash-a") is None
    finally:
        await h2.stop()


# ---- watch mechanics ----------------------------------------------------------------------------------------


async def test_gone_relists_and_dropped_watch_reconnects(k8s):
    h = mk(k8s)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        lists = k8s.lists["pods"]
        k8s.bookmark()
        k8s.error_gone()  # ERROR 410 in the stream -> re-list
        await h.until(lambda: k8s.lists["pods"] > lists, timeout=5)
        k8s.add("pods", pod("after-gone", waiting="CrashLoopBackOff"))
        await h.until(lambda: sev(h, "pod/apps/after-gone") is Severity.CRIT)
        lists, watches = k8s.lists["pods"], k8s.watches["pods"]
        k8s.drop_watches()  # connection lost: re-watch (from the last resource version), no list needed
        await h.until(lambda: k8s.watches["pods"] > watches, timeout=5)
        assert k8s.lists["pods"] == lists
        k8s.gone_kinds.add("pods")  # HTTP 410 on the watch request
        k8s.drop_watches()
        await h.until(lambda: k8s.lists["pods"] > lists, timeout=5)
    finally:
        await h.stop()


async def test_only_three_watches_the_rest_is_polled(k8s):
    """ctx.http() allows 4 connections per source: more than 3 long watches would starve the lists."""
    h = mk(k8s, config={"poll_interval": 5})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert set(k8s.watches) == {"nodes", "pods", "deployments"}
        assert {"statefulsets", "daemonsets", "jobs", "cronjobs", "pvcs", "pdbs", "events"} <= set(k8s.lists)
    finally:
        await h.stop()


async def test_periodic_resync(k8s):
    h = mk(k8s, config={"resync": 0.3, "watch_timeout": 5})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        lists = k8s.lists["pods"]
        await h.until(lambda: k8s.lists["pods"] >= lists + 2, timeout=5)
    finally:
        await h.stop()


# ---- credentials, errors ----------------------------------------------------------------------------------------


async def test_wrong_token_is_auth_error_without_secret(k8s, caplog):
    caplog.set_level(logging.DEBUG)
    h = Harness(KubernetesPlugin(), {"api_server": k8s.url}, {"token": "wrong-token-marker-4321"})
    with pytest.raises(AuthError) as e:
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.sessions.close()
    assert "wrong-token-marker-4321" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_malformed_answer_is_a_failure_not_an_empty_cluster(k8s):
    k8s.garbage_lists = True
    h = mk(k8s)
    with pytest.raises(ConnectionError, match="unreachable"):
        await asyncio.wait_for(h.plugin.run(h.ctx), 10)
    await h.sessions.close()
    assert not h.snaps  # nothing invented


async def test_kind_not_served_is_ignored_not_a_failure(k8s, caplog):
    # an API group the cluster does not serve (404) must not fail the source over and over
    k8s.not_served.add("pdbs")
    h = mk(k8s, interval=0.6)
    h.start()
    try:
        await h.until(lambda: h.snaps and "nodes/total" in h.last.facts)
        await asyncio.sleep(2.0)  # > grace: an informer counted as down would raise by now
        assert not h.task.done()
        assert h.last.facts["nodes/total"] == 3
        assert "pdbs: not served" in caplog.text
    finally:
        await h.stop()


async def test_forbidden_resource_names_the_role(k8s):
    k8s.forbidden.add("jobs")
    h = mk(k8s)
    with pytest.raises(AuthError, match="ClusterRole"):
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.sessions.close()


async def test_scheduler_shows_auth_failed(k8s, clock, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("K8S_TEST_TOKEN", "wrong-token-marker-4321")
    store = Store(clock=clock)
    park = asyncio.Event()

    async def sleep(_):
        await park.wait()

    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, sleep=sleep, clock=clock)
    sched.start([PluginConfig("kube", "kubernetes", {"id": "kube", "type": "kubernetes", "api_server": k8s.url,
                                                      "token_env": "K8S_TEST_TOKEN"})])
    for _ in range(300):
        if store.view("kube").status.state is SourceState.AUTH_FAILED:
            break
        await asyncio.sleep(0.02)
    st = store.view("kube").status
    park.set()
    await sched.stop()
    await sessions.close()
    assert st.state is SourceState.AUTH_FAILED
    assert "wrong-token-marker-4321" not in (st.last_error or "") + caplog.text


async def test_unreachable_api_server_fails_with_old_data_kept(k8s, clock):
    store = Store(clock=clock)
    park = asyncio.Event()

    async def sleep(_):
        await park.wait()

    os.environ["K8S_TEST_TOKEN2"] = TOKEN
    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, sleep=sleep, clock=clock)
    sched.start([PluginConfig("kube", "kubernetes", {"id": "kube", "type": "kubernetes", "api_server": k8s.url,
                                                      "token_env": "K8S_TEST_TOKEN2", "interval": 1})])
    try:
        for _ in range(300):
            if store.view("kube").facts:
                break
            await asyncio.sleep(0.02)
        assert store.view("kube").status.state is SourceState.FRESH
        await k8s.stop()
        for _ in range(500):
            if store.view("kube").status.state is SourceState.FAILED:
                break
            await asyncio.sleep(0.02)
        v = store.view("kube")
        assert v.status.state is SourceState.FAILED and v.facts["nodes/total"] == 3
        assert "unreachable" in (v.status.last_error or "")
        clock.advance(90)
        assert store.view("kube").age == 90
    finally:
        park.set()
        await sched.stop()
        await sessions.close()
        os.environ.pop("K8S_TEST_TOKEN2", None)


def _self_signed_pem() -> bytes:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-ca.example.com")])
    now = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


async def test_kubeconfig_with_token_and_embedded_ca(k8s, dev_tmp, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(dev_tmp))  # never /tmp
    kc = dev_tmp / "kubeconfig"
    kc.write_text(f"""apiVersion: v1
kind: Config
current-context: lab
clusters:
- name: lab
  cluster: {{server: "{k8s.url}", certificate-authority-data: "{b64encode(_self_signed_pem()).decode()}"}}
users:
- name: reader
  user: {{token: {TOKEN}}}
contexts:
- name: lab
  context: {{cluster: lab, user: reader}}
""")
    p = KubernetesPlugin()
    h = Harness(p, {"kubeconfig": str(kc)})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.last.facts["nodes/total"] == 3
        assert p._tmp and os.path.exists(os.path.join(p._tmp[0], "ca.crt"))
    finally:
        await h.stop()
    assert p._tmp == []  # the temporary CA file is removed again


def _kc(server: str, users: str, extra_ctx: bool = True, ca: str = "") -> str:
    return f"""apiVersion: v1
kind: Config
current-context: lab
clusters:
- name: lab
  cluster: {{server: "{server}"{ca}}}
- name: other
  cluster: {{server: "https://other.example.com"}}
users:
{users}
contexts:
- name: lab
  context: {{cluster: lab, user: reader}}
- name: other
  context: {{cluster: other, user: reader}}
"""


def test_kubeconfig_client_certificate_goes_to_private_files(dev_tmp, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(dev_tmp))
    users = f"""- name: reader
  user: {{client-certificate-data: {b64encode(b"CERT").decode()}, client-key-data: {b64encode(b"KEY").decode()}}}"""
    tmp: list[str] = []
    ep = K.parse_kubeconfig(_kc("https://k.example.com", users), None, tmp, None)
    assert ep.client_cert and ep.client_key and ep.token() == "" and ep.headers() == {}
    assert open(ep.client_key, "rb").read() == b"KEY"
    assert oct(os.stat(ep.client_key).st_mode & 0o777) == "0o600"
    assert oct(os.stat(os.path.dirname(ep.client_key)).st_mode & 0o777) == "0o700"
    assert ep.http_options()["client_cert"] == ep.client_cert
    p = KubernetesPlugin()
    p._tmp = tmp
    p._cleanup()
    assert not os.path.exists(ep.client_key)
    with pytest.raises(ValueError, match="client key"):
        K.parse_kubeconfig(_kc("https://k.example.com", "- name: reader\n  user: {client-certificate-data: abc}"), None, [], None)


def test_pasted_kubeconfig_refuses_file_references_and_unsupported_auth():
    for user in ("{tokenFile: /var/run/x}", "{token: t}"):
        users = f"- name: reader\n  user: {user}"
        if "tokenFile" in user:
            with pytest.raises(ValueError, match="embed"):
                K.parse_kubeconfig(_kc("https://k.example.com", users), None, [], None)
        else:
            assert K.parse_kubeconfig(_kc("https://k.example.com", users), None, [], None).token() == "t"
    with pytest.raises(ValueError, match="embed"):
        K.parse_kubeconfig(_kc("https://k.example.com", "- name: reader\n  user: {token: t}",
                               ca=", certificate-authority: /etc/ca.crt"), None, [], None)
    with pytest.raises(ValueError, match="exec plugins"):
        K.parse_kubeconfig(_kc("https://k.example.com", "- name: reader\n  user: {exec: {command: x}}"), None, [], None)
    with pytest.raises(ValueError, match="http"):
        K.parse_kubeconfig(_kc("ftp://k", "- name: reader\n  user: {token: t}"), None, [], None)


def test_kubeconfig_contexts_names_only():
    text = _kc("https://k.example.com", "- name: reader\n  user: {token: synthetic-leak-4242}")
    assert KubernetesPlugin.contexts(text) == (["lab", "other"], "lab")
    with pytest.raises(ValueError) as e:
        KubernetesPlugin.contexts("users: [\n synthetic-leak-4242")
    assert "synthetic-leak-4242" not in str(e.value)


async def test_pasted_kubeconfig_with_context_choice_runs_and_cleans_up(k8s, dev_tmp, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(dev_tmp))
    users = f"- name: reader\n  user: {{token: {TOKEN}}}"
    text = _kc("https://unreachable.example.com", users).replace("https://unreachable.example.com", k8s.url)
    text = text.replace("https://other.example.com", "https://192.0.2.1:6443")
    p = KubernetesPlugin()
    h = Harness(p, {"context": "lab"}, {"kubeconfig_data": text})
    try:
        assert "v1.99.0" in await p.test(h.ctx)
    finally:
        await h.stop()
    assert p._tmp == [] and not [x for x in dev_tmp.iterdir() if x.name.startswith("ttywall-k8s")]
    h2 = Harness(KubernetesPlugin(), {"context": "other"}, {"kubeconfig_data": text})
    ep = h2.plugin._endpoint(h2.ctx)
    assert ep.base == "https://192.0.2.1:6443"
    h2.plugin._cleanup()
    await h2.stop()
    # a pasted kubeconfig beats the in-cluster default; the read-only rule holds
    assert k8s.violations == []


def test_client_cert_makes_an_ssl_context(dev_tmp):
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from ttywall.core.httpclient import ssl_for

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "client.example.com")])
    now = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    (dev_tmp / "c.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (dev_tmp / "c.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()))
    import ssl

    opts = {"client_cert": str(dev_tmp / "c.crt"), "client_key": str(dev_tmp / "c.key")}
    sc = ssl_for("k", opts, {})
    assert isinstance(sc, ssl.SSLContext) and sc.verify_mode == ssl.CERT_REQUIRED
    # verify: false keeps the client certificate (it only stops checking the server)
    sc = ssl_for("k", opts, {"verify": False})
    assert isinstance(sc, ssl.SSLContext) and sc.verify_mode == ssl.CERT_NONE and not sc.check_hostname
    with pytest.raises(ValueError, match="fingerprint"):
        ssl_for("k", opts, {"fingerprint": "00" * 32})


def test_kubeconfig_errors_never_quote_the_file(dev_tmp):
    # a path set in the web interface can point at any file the server can read: an error must not quote it
    bad = dev_tmp / "notyaml"
    bad.write_text('users: [{name: u, user: {token: "synthetic-leak-9999"}}]\n  oops: [\n\tsynthetic-leak-9999\n')
    for content in (None, "just-a-string-synthetic-leak-9999\n"):
        if content is not None:
            bad.write_text(content)
        with pytest.raises(ValueError) as e:
            K.load_kubeconfig(str(bad), None, [])
        assert "synthetic-leak-9999" not in str(e.value) and "kubeconfig" in str(e.value)


def test_in_cluster_endpoint_rereads_rotating_token(dev_tmp, monkeypatch):
    monkeypatch.setattr(K, "SA_DIR", str(dev_tmp))
    (dev_tmp / "token").write_text("tok-one\n")
    (dev_tmp / "ca.crt").write_text("x")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "192.0.2.10")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    from ttywall.plugin_api import Context
    ctx = Context("k", {}, publish=lambda s: None, set_status=lambda *a: None)
    ep = KubernetesPlugin()._endpoint(ctx)
    assert ep.base == "https://192.0.2.10:443" and ep.ca_file == f"{dev_tmp}/ca.crt" and ep.token() == "tok-one"
    (dev_tmp / "token").write_text("tok-two\n")
    assert ep.token() == "tok-two"
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST")
    with pytest.raises(ValueError, match="not running in a cluster"):
        KubernetesPlugin()._endpoint(ctx)


async def test_test_method(k8s):
    h = mk(k8s)
    assert "v1.99.0" in await h.plugin.test(h.ctx)
    await h.stop()
    bad = Harness(KubernetesPlugin(), {"api_server": k8s.url}, {"token": "nope"})
    with pytest.raises(AuthError):
        await bad.plugin.test(bad.ctx)
    await bad.stop()


async def test_keepalive_and_secret_hygiene(k8s, caplog):
    caplog.set_level(logging.DEBUG)
    h = mk(k8s, interval=0.3)
    h.start()
    try:
        await h.until(lambda: any(s is SourceState.FRESH for s, _ in h.statuses), timeout=3)
        k8s.add("pods", pod("crash", waiting="CrashLoopBackOff"))
        await h.until(lambda: h.item("pod/apps/crash"))
    finally:
        await h.stop()
    blob = json.dumps([[i.__dict__ for i in s.items] + [dict(s.facts)] for s in h.snaps], default=str) + caplog.text
    assert TOKEN not in blob and "synthetic" not in json.dumps([dict(s.facts) for s in h.snaps])  # env values are not collected


# ---- unhealthy pods, metrics ---------------------------------------------------------------------------------------


def test_quantities():
    q = K.parse_quantity
    assert q("250m") == 0.25 and q("123456789n") == pytest.approx(0.123456789) and q("2") == 2.0
    assert q("128Mi") == 128 * 2**20 and q("1G") == 1e9 and q("1500Ki") == 1500 * 1024 and q("4") == 4
    assert q("junk") is None and q(None) is None and q("5Zi") is None


def rpod(name, ns="apps", ready="True", ready_since="2099-01-01T11:00:00Z", restarts=0, phase="Running", reason=None,
         owner=None, deleted=None, created="2099-01-01T10:00:00Z"):
    p = pod(name, ns, phase=phase, created=created)
    p["status"]["containerStatuses"] = [{"name": "app", "ready": ready == "True", "restartCount": restarts,
                                         "state": {"running": {}}}]
    p["status"]["conditions"].append({"type": "Ready", "status": ready, "lastTransitionTime": ready_since})
    if reason:
        p["status"]["reason"] = reason
    if owner:
        p["metadata"]["ownerReferences"] = [{"kind": owner, "name": "x"}]
    if deleted:
        p["metadata"]["deletionTimestamp"] = deleted
    return p


NOW = "2099-01-01T12:00:00Z"


def ts_of(s):
    return K.ts(s)


async def test_unhealthy_pods_reasons_grace_and_severity(k8s):
    k8s.add("pods", rpod("slow-start", ready="False", ready_since="2099-01-01T11:58:00Z"))  # 2 min: inside the grace
    k8s.add("pods", rpod("not-ready", ready="False"))  # an hour
    k8s.add("pods", rpod("evicted", phase="Failed", reason="Evicted"))
    k8s.add("pods", rpod("job-fail", phase="Failed", reason="BackoffLimitExceeded", owner="Job"))
    k8s.add("pods", rpod("stuck", deleted="2099-01-01T11:00:00Z"))
    k8s.add("pods", pod("waiting", phase="Pending", created="2099-01-01T11:59:00Z"))
    h = mk(k8s, Clock(ts_of(NOW)))
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("pod/apps/not-ready"))
        f = h.last.facts
        assert sev(h, "pod/apps/not-ready") is Severity.WARN
        assert sev(h, "pod/apps/evicted") is Severity.WARN and f["unh/apps/evicted/reason"] == "Evicted"
        assert sev(h, "pod/apps/stuck") is Severity.WARN and f["unh/apps/stuck/reason"] == "Terminating"
        # inside the grace period: listed for the widget, not a problem
        assert h.item("pod/apps/slow-start") is None and f["unh/apps/slow-start/sev"] == "ok"
        assert h.item("pod/apps/waiting") is None and f["unh/apps/waiting/reason"] == "Pending"
        # a failed pod of a Job is the Job's business; healthy pods are not listed
        assert "unh/apps/job-fail/reason" not in f and "unh/apps/web-7d9f-abcde/reason" not in f
        # problems only; the two inside their grace period are "starting"
        assert f["pods/unhealthy"] == 3 and f["pods/starting"] == 2 and f["pods/ns/apps"] >= 8
        assert f["unh/apps/not-ready/ready"] == "0/1"
        assert "past its grace period" in h.item("pod/apps/stuck").detail
    finally:
        await h.stop()


async def test_pending_says_what_it_waits_for_and_terminating_grace(k8s):
    init = pod("init-1", phase="Pending", created="2099-01-01T11:00:00Z")
    init["status"]["conditions"] = [{"type": "PodScheduled", "status": "True", "lastTransitionTime": "2099-01-01T11:00:00Z"}]
    init["status"]["initContainerStatuses"] = [
        {"name": "a", "restartCount": 0, "state": {"terminated": {"reason": "Completed"}}},
        {"name": "b", "restartCount": 0, "state": {"running": {}}}]
    init["status"]["containerStatuses"] = [{"name": "app", "restartCount": 0, "state": {"waiting": {"reason": "PodInitializing"}}}]
    k8s.add("pods", init)
    cc = pod("create-1", phase="Pending", created="2099-01-01T11:00:00Z")
    cc["status"]["conditions"] = [{"type": "PodScheduled", "status": "True", "lastTransitionTime": "2099-01-01T11:00:00Z"}]
    cc["status"]["containerStatuses"] = [{"name": "app", "restartCount": 0, "state": {"waiting": {"reason": "ContainerCreating"}}}]
    k8s.add("pods", cc)
    k8s.add("pods", rpod("leaving", deleted="2099-01-01T12:00:20Z"))  # grace period still running
    k8s.add("pods", rpod("lost", phase="Unknown", ready="False"))
    h = mk(k8s, Clock(ts_of(NOW)))
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("pod/apps/create-1") and h.item("pod/apps/lost"))
        f = h.last.facts
        assert f["unh/apps/init-1/reason"] == "Init:1/2" and "Init:1/2" in h.item("pod/apps/init-1").detail
        assert f["unh/apps/create-1/reason"] == "ContainerCreating"
        assert h.item("pod/apps/leaving") is None and f["unh/apps/leaving/sev"] == "ok"
        assert sev(h, "pod/apps/lost") is Severity.WARN and f["unh/apps/lost/reason"] == "Unknown"
    finally:
        await h.stop()


async def test_restart_threshold_within_window(k8s):
    k8s.add("pods", rpod("flappy", restarts=1))
    clock = Clock(ts_of(NOW))
    h = mk(k8s, clock, {"restart_threshold": 4, "restart_window": 600})
    h.start()
    try:
        await h.until(lambda: h.snaps and "pods/total" in h.last.facts)
        assert h.item("pod/apps/flappy") is None
        k8s.modify("pods", "apps", "flappy", lambda o: o["status"]["containerStatuses"][0].update(restartCount=5))
        await h.until(lambda: h.item("pod/apps/flappy"))
        assert sev(h, "pod/apps/flappy") is Severity.WARN and "4 restarts" in h.item("pod/apps/flappy").detail
        clock.t += 700  # the window moves past those restarts and nothing new happens
        k8s.modify("pods", "apps", "flappy", lambda o: o["metadata"].update(labels={"x": "1"}))
        k8s.modify("pods", "apps", "flappy", lambda o: o["status"]["containerStatuses"][0].update(restartCount=5))
        await h.until(lambda: h.item("pod/apps/flappy") is None, timeout=3)
    finally:
        await h.stop()


async def test_pod_namespace_filters(k8s):
    k8s.add("pods", rpod("bad-a", ready="False", ns="apps"))
    k8s.add("pods", rpod("bad-b", ready="False", ns="kube-system"))
    h = mk(k8s, Clock(ts_of(NOW)), {"pod_namespaces": ["apps"]})
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("pod/apps/bad-a"))
        assert h.item("pod/kube-system/bad-b") is None and "unh/kube-system/bad-b/reason" not in h.last.facts
    finally:
        await h.stop()
    h2 = mk(k8s, Clock(ts_of(NOW)), {"pod_exclude_namespaces": ["apps"]})
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.item("pod/kube-system/bad-b"))
        assert h2.item("pod/apps/bad-a") is None
    finally:
        await h2.stop()


async def test_metrics_facts_and_network_rate(k8s):
    h = mk(k8s, config={"poll_interval": 5}, interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and "node/node1/cpu" in h.last.facts and "node/node1/disk_used" in h.last.facts)
        f = h.last.facts
        assert f["metrics/nodes"] == f["metrics/pods"] == f["metrics/kubelet"] == "ok"
        assert f["node/node1/cpu"] == 1.5 and f["node/node1/alloc_cpu"] == 4.0
        assert f["node/node2/cpu"] == pytest.approx(3.4) and f["node/node2/mem"] == 7168 * 2**20
        assert f["node/node1/disk_size"] == 200 * 2**30 and f["node/node1/started"] > 0
        assert f["top/apps/web-7d9f-abcde/cpu"] == 0.75 and f["top/apps/db-0/mem"] == 2 * 2**30
        assert "node/node1/net_rx" not in f  # one sample is not a rate
        k8s.net_bytes += 3_000_000
        await h.until(lambda: "node/node1/net_rx" in h.last.facts, timeout=4)
        assert h.last.facts["node/node1/net_rx"] > 0 and h.last.facts["node/node1/net_tx"] > 0
        assert k8s.violations == [] and sorted(set(k8s.summary_requests)) == ["node1", "node2", "node3"]
    finally:
        await h.stop()


@pytest.mark.parametrize("code,word", [(403, "denied"), (404, "absent"), (503, "absent")])
async def test_metrics_unavailable_is_a_hint_not_a_failure(k8s, code, word):
    k8s.metrics_status = {"nodes": code, "pods": code, "summary": code}
    h = mk(k8s, interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("metrics/kubelet") == word)
        f = h.last.facts
        assert f["metrics/nodes"] == f["metrics/pods"] == word and f["nodes/total"] == 3
        assert not any(k.endswith("/cpu") or k.startswith("top/") for k in f)
        assert all(st is not SourceState.AUTH_FAILED and st is not SourceState.FAILED for st, _ in h.statuses)
        from tests.plugins.harness import render
        from ttywall.render.term import LINUX
        out = render(KubernetesPlugin.widgets["node_usage"]({}), view_of(h.last, now=T0), 100, 10, LINUX)
        assert "CPU" not in out.splitlines()[0] and "metrics.k8s.io" in out and "nodes/proxy" in out
        top = render(KubernetesPlugin.widgets["top_pods"]({}), view_of(h.last, now=T0), 60, 6, LINUX)
        assert "metrics.k8s.io" in top
    finally:
        await h.stop()


async def test_metrics_recover_and_can_be_switched_off(k8s):
    k8s.metrics_status = {"nodes": 404, "pods": 404, "summary": 404}
    h = mk(k8s, interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("metrics/nodes") == "absent")
        k8s.metrics_status = {}
        await h.until(lambda: h.last.facts.get("metrics/nodes") == "ok", timeout=10)
    finally:
        await h.stop()
    off = mk(k8s, config={"metrics": False})
    off.start()
    try:
        await off.until(lambda: off.snaps)
        assert off.last.facts["metrics/nodes"] == "off" and k8s.count("GET", "metrics.k8s.io") <= 6
        before = k8s.count("GET", "metrics.k8s.io")
        await asyncio.sleep(0.5)
        assert k8s.count("GET", "metrics.k8s.io") == before
    finally:
        await off.stop()


async def test_kubelet_stats_are_opt_in(k8s):
    h = mk(k8s, config={"kubelet_stats": False}, interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("metrics/nodes") == "ok" and "node/node1/cpu" in h.last.facts)
        await asyncio.sleep(0.5)
        assert h.last.facts["metrics/kubelet"] == "off" and k8s.summary_requests == []
        assert not any("/proxy/" in p for _, p, _ in k8s.requests)
        from tests.plugins.harness import render
        from ttywall.render.term import LINUX
        out = render(KubernetesPlugin.widgets["node_usage"]({}), view_of(h.last, now=T0), 120, 8, LINUX)
        assert "CPU" in out and "DISK" not in out and "nodes/proxy" not in out and "kubelet" not in out
    finally:
        await h.stop()
    assert KubernetesPlugin.config_schema["properties"]["kubelet_stats"]["default"] is False


async def test_metrics_with_namespaces_use_namespaced_paths(k8s):
    h = mk(k8s, config={"namespaces": ["apps"]}, interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("metrics/pods") == "ok")
        assert not any(p.endswith("v1beta1/pods") for _, p, _ in k8s.requests)
        assert any(p == "/apis/metrics.k8s.io/v1beta1/namespaces/apps/pods" for _, p, _ in k8s.requests)
        assert "top/kube-system/coredns-1/cpu" not in h.last.facts
    finally:
        await h.stop()


# ---- golden frames ------------------------------------------------------------------------------------------------


@pytest.fixture
async def golden_view():
    k = FakeK8s()
    k.url = await k.start()
    k.add("pods", pod("web-crash", waiting="CrashLoopBackOff"))
    k.add("pods", pod("queue-0", phase="Pending", created="2099-01-01T11:00:00Z"))
    k.add("deployments", {"metadata": {"name": "queue", "namespace": "apps", "creationTimestamp": "2098-12-01T00:00:00Z"},
                          "spec": {"replicas": 3}, "status": {"readyReplicas": 1, "conditions": [
                              {"type": "Available", "status": "False", "lastTransitionTime": "2099-01-01T11:00:00Z"}]}})
    k.add("deployments", {"metadata": {"name": "cache", "namespace": "apps", "creationTimestamp": "2098-12-01T00:00:00Z"},
                          "spec": {"replicas": 1}, "status": {"readyReplicas": 0, "conditions": [
                              {"type": "Available", "status": "False", "lastTransitionTime": "2099-01-01T11:00:00Z"}]}})
    k.modify("nodes", None, "node3", lambda o: o["spec"].update(unschedulable=True))
    k.modify("nodes", None, "node2", lambda o: [c.update(status="False", reason="KubeletNotReady") for c in o["status"]["conditions"] if c["type"] == "Ready"])
    k.modify("nodes", None, "node2", lambda o: o["metadata"].setdefault("annotations", {}).update({"ttywall/maintenance": "true"}))
    h = mk(k, Clock(ts_of("2099-01-01T12:00:00Z")))
    h.start()
    await h.until(lambda: h.snaps and h.item("workload/deployments/apps/cache") and h.item("pod/apps/queue-0") and
                  h.last.facts.get("metrics/kubelet") == "ok")
    snap = h.last
    await h.stop()
    await k.stop()
    return view_of(snap, now=ts_of("2099-01-01T12:00:00Z"))


@pytest.mark.parametrize("widget", sorted(set(KubernetesPlugin.widgets) - {"node_usage", "pods_unhealthy", "top_pods",
                                                                         "pods_summary"}))
def test_widget_golden_frames(golden_view, widget):
    check_golden(f"kubernetes_{widget}", KubernetesPlugin.widgets[widget]({}), golden_view)


@pytest.fixture
async def rich_view():
    """Several namespaces, every kind of unhealthy pod, metrics from the fake (network rates pinned)."""
    k = FakeK8s()
    k.url = await k.start()
    k.pod_usage.update({("data", "pg-0"): ("1200m", "3584Mi"), ("data", "pg-1"): ("300m", "3Gi"),
                        ("ns-a", "worker-1"): ("2100m", "900Mi"), ("ns-a", "worker-2"): ("15m", "64Mi")})
    for n in ("worker-1", "worker-2"):
        k.add("pods", rpod(n, ns="ns-a"))
    for n in ("pg-0", "pg-1"):
        k.add("pods", rpod(n, ns="data"))
    k.add("pods", pod("web-crash", waiting="CrashLoopBackOff"))
    k.add("pods", pod("img-1", ns="ns-a", waiting="ImagePullBackOff"))
    k.add("pods", pod("oom-1", ns="data", terminated="2099-01-01T11:55:00Z"))
    k.add("pods", pod("queue-0", phase="Pending", created="2099-01-01T11:00:00Z"))
    k.add("pods", pod("batch-9", ns="ns-a", phase="Pending", created="2099-01-01T11:58:00Z"))
    k.add("pods", rpod("old-1", ns="ns-a", phase="Failed", reason="Evicted", created="2098-12-30T00:00:00Z"))
    k.add("pods", rpod("web-9", ready="False", restarts=2))
    k.modify("nodes", None, "node3", lambda o: o["spec"].update(unschedulable=True))
    k.node_usage["node2"] = ("3700m", "11Gi")
    h = mk(k, Clock(ts_of(NOW)), interval=0.3)
    h.start()
    await h.until(lambda: h.snaps and h.last.facts.get("metrics/kubelet") == "ok" and "top/data/pg-0/cpu" in h.last.facts
                  and h.item("pod/apps/web-9"))
    k.net_bytes += 5_000_000
    await h.until(lambda: "node/node1/net_rx" in h.last.facts, timeout=4)
    snap = h.last
    await h.stop()
    await k.stop()
    facts = dict(snap.facts)
    for i, n in enumerate(("node1", "node2", "node3")):  # rates depend on timing: pin them
        facts[f"node/{n}/net_rx"], facts[f"node/{n}/net_tx"] = 1.5e6 / (i + 1), 2.5e5 * (i + 1)
    from ttywall.core.state import Snapshot
    return view_of(Snapshot(items=snap.items, facts=facts), now=ts_of(NOW))


@pytest.mark.parametrize("widget,options", [
    ("node_usage", {}), ("nodes", {"long": True}), ("pods_unhealthy", {}), ("top_pods", {}),
    ("top_pods", {"by": "memory", "max": 5}), ("pods_summary", {})])
def test_new_widget_golden_frames(rich_view, widget, options):
    name = {"nodes": "nodes_long", "top_pods": "top_pods" + ("_mem" if options.get("by") else "")}.get(widget, widget)
    check_golden(f"kubernetes_{name}", KubernetesPlugin.widgets[widget](options), rich_view, K8S_SIZES)


def test_role_labels_option(rich_view):
    """Other node-role labels are tags: shown only when the widget option names them."""
    from ttywall.core.state import Snapshot
    facts = dict(rich_view.facts)
    facts["node/node2/tags"] = "app-a,avx"
    facts["node/node1/tags"] = "avx"
    v = view_of(Snapshot(items=list(rich_view.items), facts=facts), now=rich_view.now)
    plain = render(KubernetesPlugin.widgets["node_usage"]({}), v, 200, 12, LINUX_BLOCKS)
    assert "avx" not in plain and "app-a" not in plain
    named = render(KubernetesPlugin.widgets["node_usage"]({"role_labels": ["avx", "app-a"]}), v, 200, 12, LINUX_BLOCKS)
    assert "worker,avx,app-a" in named and "control-plane,avx" in named


def test_top_pods_value_column_in_narrow_box(rich_view):
    """The value column is reserved first, then the bar; the name is cut in the middle."""
    for w in (14, 20, 30, 40):
        out = render(KubernetesPlugin.widgets["top_pods"]({}), rich_view, w, 6, LINUX_BLOCKS).splitlines()[1:6]
        assert [line.rstrip()[-4:].strip() for line in out][:2] == ["2.10", "1.20"], (w, out)
    narrow = render(KubernetesPlugin.widgets["top_pods"]({}), rich_view, 24, 6, LINUX_BLOCKS)
    assert "apps/w\u2026abcde" in narrow, narrow


def test_meter_widgets_in_tiny_boxes(rich_view):
    """top_pods and pods_summary render down to one cell wide; the value stays whole from 8 cells."""
    for widget in ("top_pods", "pods_summary"):
        for w in range(1, 16):
            out = render(KubernetesPlugin.widgets[widget]({}), rich_view, w, 6, LINUX_BLOCKS).split("--- fg")[0]
            if widget == "top_pods" and w >= 8:
                assert out.splitlines()[1].endswith("2.10"), (w, out)


def test_unhealthy_widget_filters_and_empty(rich_view):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    only = render(KubernetesPlugin.widgets["pods_unhealthy"]({"namespaces": ["data"]}), rich_view, 100, 10, LINUX)
    assert "data/oom-1" in only and "ns-a/img-1" not in only
    gone = render(KubernetesPlugin.widgets["pods_unhealthy"]({"exclude_namespaces": ["apps", "ns-a", "data"]}),
                  rich_view, 100, 10, LINUX)
    assert "all" in gone and "healthy" in gone
    top = render(KubernetesPlugin.widgets["top_pods"]({"namespaces": ["data"]}), rich_view, 60, 8, LINUX)
    assert "data/pg-0" in top and "ns-a/worker-1" not in top


def test_widgets_survive_empty_and_stale_views():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    for factory in KubernetesPlugin.widgets.values():
        for w, h in ((40, 8), (1, 1), (0, 0), (10, 2)):
            render(factory({}), view_of(Snapshot(), state=SourceState.STALE, age=500), w, h, LINUX)


async def test_node_roles_only_list_standard_roles():
    k = FakeK8s()
    k.url = await k.start()
    k.modify("nodes", None, "node3", lambda o: o["metadata"].setdefault("labels", {}).update(
        {"node-role.kubernetes.io/control-plane": "", "node-role.kubernetes.io/gpu": "", "node-role.kubernetes.io/etcd": ""}))
    k.modify("nodes", None, "node2", lambda o: o["metadata"].setdefault("labels", {}).update(
        {"node-role.kubernetes.io/gpu": ""}))
    h = mk(k, Clock(ts_of(NOW)), interval=0.3)
    h.start()
    try:
        await h.until(lambda: h.snaps and "node/node3/roles" in h.last.facts)
        f = h.last.facts
        assert "gpu" not in f["node/node3/roles"] and "control-plane" in f["node/node3/roles"]
        assert "etcd" in f["node/node3/roles"]
        assert "gpu" not in f["node/node2/roles"]
    finally:
        await h.stop()
        await k.stop()


def test_nodes_are_grouped_by_role_when_there_is_room(rich_view):
    for name in ("node_usage", "nodes"):
        out = render(KubernetesPlugin.widgets[name]({}), rich_view, 120, 8, LINUX).splitlines()
        assert out[1].startswith("v control-plane  1 node") and out[2].startswith("  node1"), out
        assert out[3].startswith("v worker  2 nodes") and out[4].startswith("  node2"), out
        assert "ROLES" not in out[0]
        assert render(KubernetesPlugin.widgets[name]({}), rich_view, 120, 8, LINUX_BLOCKS).splitlines()[1].startswith("\u25bc ")
        # four lines: no room for the headings, every node stays, with its role in the column
        short = render(KubernetesPlugin.widgets[name]({}), rich_view, 120, 4, LINUX)
        assert "ROLES" in short and all(n in short for n in ("node1", "node2", "node3")) and "control-plane  1" not in short
        for off in ({"group_by": "none"}, {"roles": False}):
            flat = render(KubernetesPlugin.widgets[name](off), rich_view, 120, 8, LINUX).splitlines()
            assert flat[1].startswith("node1"), (off, flat)
        named = render(KubernetesPlugin.widgets[name]({"role_labels": ["avx"]}), rich_view, 160, 8, LINUX)
        assert "ROLES" in named


def test_workloads_are_grouped_by_namespace_with_meters():
    from ttywall.core.state import Snapshot

    facts = {"workloads/total": 5, "workloads/ok": 2}
    for ref, ready, want in (("Deployment/apps/cache", 0, 1), ("Deployment/apps/queue", 1, 3),
                             ("StatefulSet/data/pg", 2, 3)):
        facts[f"workload/{ref}/ready"], facts[f"workload/{ref}/desired"] = ready, want
    v = view_of(Snapshot(facts=facts), now=T0)
    out = render(KubernetesPlugin.widgets["workloads"]({}), v, 80, 10, LINUX).splitlines()
    assert out[2].startswith("v apps  2 degraded") and out[3].startswith("  cache") and out[5].startswith("v data"), out
    assert "\u2591" * 8 + " 0/1" in out[3] and "\u2588" in out[4], out
    flat = render(KubernetesPlugin.widgets["workloads"]({}), v, 80, 6, LINUX)  # no room for the headings
    assert "v apps" not in flat and "apps/cache" in flat and "data/pg" in flat
    for w in range(1, 30):
        render(KubernetesPlugin.widgets["workloads"]({}), v, w, 10, LINUX)


def test_node_usage_uses_the_box_width_and_can_hide_roles(rich_view):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS
    narrow = render(KubernetesPlugin.widgets["node_usage"](FLAT), rich_view, 100, 8, LINUX_BLOCKS).splitlines()
    wide = render(KubernetesPlugin.widgets["node_usage"](FLAT), rich_view, 192, 8, LINUX_BLOCKS).splitlines()

    def longest_bar(rows):
        import re
        return max((len(m) for r in rows[:6] for m in re.findall(r"[█░▒▓]+", r)), default=0)

    assert longest_bar(wide) >= longest_bar(narrow) + 12  # the bars grow with the box
    assert "ROLES" in wide[0]
    no_roles = render(KubernetesPlugin.widgets["node_usage"]({"roles": False}), rich_view, 192, 8, LINUX_BLOCKS)
    assert "ROLES" not in no_roles.splitlines()[0]
    nodes = render(KubernetesPlugin.widgets["nodes"]({"roles": False}), rich_view, 100, 8, LINUX_BLOCKS)
    assert "ROLES" not in nodes.splitlines()[0] and "STATUS" in nodes.splitlines()[0]


def test_node_usage_long_version_and_net_do_not_take_the_bars_width(rich_view):
    import re
    from dataclasses import replace
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS

    def with_values(ver, rx, tx):
        facts = dict(rich_view.facts)
        for n in ("node1", "node2", "node3"):
            facts[f"node/{n}/version"] = ver
            facts[f"node/{n}/net_rx"], facts[f"node/{n}/net_tx"] = rx, tx
        return replace(rich_view, facts=facts)

    def bars(v, w=160, h=45):
        rows = render(KubernetesPlugin.widgets["node_usage"](FLAT), v, w, h, LINUX_BLOCKS).splitlines()
        return rows, max(len(m) for r in rows[1:4] for m in re.findall(r"[█░▒▓]+", r))

    base = bars(rich_view)[1]
    for ver, rx, tx, want in (("v1.31.4+k3s1", 1.5e6, 2.5e5, ("v1.31.4", "1.4M/244K")),
                              ("v1.30.2-eks-1552ad0", 12e3, 3e3, ("v1.30.2", "12K/2.9K")),
                              ("v1.32.0", 123e6, 45e6, ("v1.32.0", "117M/43M")),
                              ("v1.31.4+k3s1-very-long", 123456789012, 987654321098, ("v1.31.4", "115G/920G"))):
        v = with_values(ver, rx, tx)
        for w, h in ((160, 45), (240, 67)):
            rows, longest = bars(v, w, h)
            assert "…" not in rows[1], (ver, w, rows[1])  # shortened, never cut
            assert all(t in rows[1] for t in want), (want, rows[1])
            assert "ROLES" in rows[0] and "DISK" in rows[0]
            assert ("UPTIME" in rows[0]) == (w >= 200) and ("  UP " in rows[0]) == (w < 200)  # short headers below 200
        assert bars(v)[1] >= base  # long text costs the bars nothing at 160x45


def test_short_version_and_net_text():
    from ttywall.plugins.kubernetes import _hb_short, _short_version
    assert _short_version("v1.31.4") == "v1.31.4" and _short_version("v1.31.10") == "v1.31.10"
    assert _short_version("v1.31.4+k3s1") == "v1.31.4" and _short_version("v1.29.6-gke.1038001") == "v1.29.6"
    assert _short_version("some-custom-build") == "some-custom-build"  # not a version: left for the ellipsis
    assert [_hb_short(x) for x in (512, 1536, 42.9 * 2**20, 9.96 * 2**20, 1023.9 * 2**10)] == \
        ["512B", "1.5K", "43M", "10M", "1024K"]


def test_node_usage_short_headers_give_the_bars_cells(rich_view, monkeypatch):
    import re
    from dataclasses import replace
    from ttywall.plugins import kubernetes as k
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS

    def longest(w, v=rich_view):
        rows = render(KubernetesPlugin.widgets["node_usage"](FLAT), v, w, 8, LINUX_BLOCKS).splitlines()
        return rows, max(len(m) for r in rows[1:4] for m in re.findall(r"[█░▒▓]+", r))

    rows, with_short = longest(160)
    assert "NET" in rows[0] and "UPTIME" not in rows[0] and "…" not in rows[0]
    with monkeypatch.context() as m:
        m.setattr(k, "SHORT_HEADERS_BELOW", 0)
        rows_full, with_full = longest(160)
    assert "UPTIME" in rows_full[0] and with_short > with_full

    facts = dict(rich_view.facts)  # nodes up for hundreds of days: UP keeps "400d" whole on narrow boxes too
    for n in ("node1", "node2", "node3"):
        facts[f"node/{n}/started"] = rich_view.now - 400 * 86400
    long_up = replace(rich_view, facts=facts)
    for w in (80, 100, 120, 160):
        rows, _ = longest(w, long_up)
        assert "400d" in rows[1], (w, rows[1])


async def test_problem_start_time_survives_a_restart(k8s):
    clock = Clock()
    h = mk(k8s, clock)
    k8s.add("pods", pod("web-crash", waiting="CrashLoopBackOff"))
    h.start()
    try:
        await h.until(lambda: h.snaps and sev(h, "pod/apps/web-crash") is Severity.CRIT)
        since = h.item("pod/apps/web-crash").since
        await h.until(lambda: "pod/apps/web-crash" in ((h.ctx.load_state() or {}).get("since") or {}))
        saved = h.ctx.load_state()
    finally:
        await h.stop()
    clock.t += 900  # ttywall restarted fifteen minutes later: the problem keeps its start time
    h2 = mk(k8s, clock)
    h2.ctx.save_state(saved)
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and sev(h2, "pod/apps/web-crash") is Severity.CRIT)
        assert h2.item("pod/apps/web-crash").since == since
        k8s.delete("pods", "apps", "web-crash")  # recovered: its saved start time goes too
        await h2.until(lambda: "pod/apps/web-crash" not in ((h2.ctx.load_state() or {}).get("since") or {}))
    finally:
        await h2.stop()


def test_node_usage_age_of_1000_days_is_not_cut(rich_view):
    from dataclasses import replace
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS

    facts = dict(rich_view.facts)
    for n in ("node1", "node2", "node3"):
        facts[f"node/{n}/created"] = rich_view.now - 1400 * 86400
    old = replace(rich_view, facts=facts)
    for name in ("node_usage", "nodes"):
        for w in (80, 100, 120, 160, 240):
            rows = render(KubernetesPlugin.widgets[name](FLAT), old, w, 8, LINUX_BLOCKS).splitlines()
            assert "1400d" in rows[1], (name, w, rows[1])


def test_unhealthy_pods_age_of_1000_days_is_not_cut(rich_view):
    from dataclasses import replace
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS

    facts = dict(rich_view.facts)
    for k in list(facts):
        if k.startswith("unh/") and k.endswith("/created"):
            facts[k] = rich_view.now - 1400 * 86400
    old = replace(rich_view, facts=facts)
    # narrow boxes (40-62 cells wide) are where a 3-cell AGE was cut to "14…"; the full sizes must keep it too
    for w, h in ((40, 8), (44, 8), (52, 8), (60, 8), (80, 24), (160, 45), (240, 67)):
        text = render(KubernetesPlugin.widgets["pods_unhealthy"]({}), old, w, h, LINUX_BLOCKS)
        assert "1400d" in text and "14…" not in text, (w, text)


async def test_restart_window_survives_a_restart(k8s):
    k8s.add("pods", rpod("flappy", restarts=1))
    clock = Clock(ts_of(NOW))
    cfg = {"restart_threshold": 4, "restart_window": 600}
    h = mk(k8s, clock, cfg)
    h.start()
    try:
        await h.until(lambda: h.snaps and "pods/total" in h.last.facts)
        k8s.modify("pods", "apps", "flappy", lambda o: o["status"]["containerStatuses"][0].update(restartCount=5))
        await h.until(lambda: h.item("pod/apps/flappy"))
        await h.until(lambda: "pod/apps/flappy" in ((h.ctx.load_state() or {}).get("restarts") or {}))
        saved = h.ctx.load_state()
    finally:
        await h.stop()
    assert "ttywall" not in str(saved).lower() and "token" not in str(saved).lower()
    clock.t += 60  # ttywall restarted a minute later: the four restarts are still inside the window
    h2 = mk(k8s, clock, cfg)
    h2.ctx.save_state(saved)
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.item("pod/apps/flappy"))
        assert "4 restarts" in h2.item("pod/apps/flappy").detail
    finally:
        await h2.stop()
    h3 = mk(k8s, clock, cfg)  # without the saved state the count starts again
    h3.start()
    try:
        await h3.until(lambda: h3.snaps and "pods/total" in h3.last.facts)
        assert h3.item("pod/apps/flappy") is None
    finally:
        await h3.stop()


async def test_server_version_fact(k8s):
    h = mk(k8s, interval=0.6)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("version") == "v1.99.0")
        assert h.last.facts["nodes/total"] == 3
    finally:
        await h.stop()


async def test_server_version_failure_is_not_a_source_failure(k8s):
    k8s.version_status = 403
    h = mk(k8s, interval=0.6)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("nodes/total") == 3)
        await asyncio.sleep(0.5)
        assert "version" not in h.last.facts
        assert all(st is not SourceState.AUTH_FAILED and st is not SourceState.FAILED for st, _ in h.statuses)
    finally:
        await h.stop()


def test_backup_cronjobs_offered_to_the_backups_widget():
    from ttywall.plugins.kubernetes import evaluate

    last = "2099-01-02T03:00:00Z"
    cj = lambda ns, n, status: {"metadata": {"name": n, "namespace": ns}, "spec": {"schedule": "0 3 * * *"}, "status": status}
    caches = {"cronjobs": {("apps", "Db-Backup"): cj("apps", "Db-Backup", {"lastSuccessfulTime": last}),
                           ("apps", "cleanup"): cj("apps", "cleanup", {}),
                           ("apps", "files-backup"): cj("apps", "files-backup", {})}}
    now = ts_of("2099-01-02T12:00:00Z")
    items = {i.key: i for i in evaluate(caches, now, {"backup_cronjobs": ["apps/*-backup"]}, {}, "m")[0]}
    assert set(k for k in items if k.startswith("backup/")) == {"backup/apps/Db-Backup", "backup/apps/files-backup"}
    assert items["backup/apps/Db-Backup"].labels["backup_last_ok"] == f"{ts_of(last):.0f}"
    assert items["backup/apps/files-backup"].labels["backup_last_ok"] == ""
    assert all(i.severity is Severity.OK for k, i in items.items() if k.startswith("backup/"))


def test_late_backup_cronjob_is_a_problem():
    from ttywall.plugins.kubernetes import evaluate

    cj = lambda n, status: {"metadata": {"name": n, "namespace": "apps", "creationTimestamp": "2099-01-01T00:00:00Z"},
                            "spec": {"schedule": "0 3 * * *"}, "status": status}
    caches = {"cronjobs": {("apps", "a-backup"): cj("a-backup", {"lastSuccessfulTime": "2099-01-02T03:00:00Z"}),
                           ("apps", "b-backup"): cj("b-backup", {"lastSuccessfulTime": "2099-01-01T03:00:00Z"}),
                           ("apps", "c-backup"): cj("c-backup", {"lastSuccessfulTime": "2098-12-20T03:00:00Z"}),
                           ("apps", "d-backup"): cj("d-backup", {})}}
    now = ts_of("2099-01-02T12:00:00Z")
    items = {i.key: i for i in evaluate(caches, now, {"backup_cronjobs": ["apps/*"]}, {}, "m")[0]}
    sev = {k.split("/")[-1]: i.severity for k, i in items.items() if k.startswith("backup/")}
    assert sev == {"a-backup": Severity.OK, "b-backup": Severity.WARN, "c-backup": Severity.CRIT,
                   "d-backup": Severity.WARN}
    assert items["backup/apps/c-backup"].detail.startswith("backup late")
    assert items["backup/apps/c-backup"].labels["backup"] == "apps/c-backup"
    items = {i.key: i for i in evaluate(caches, now, {"backup_cronjobs": ["apps/*"], "backup_warn_age": "0",
                                                      "backup_crit_age": "10d"}, {}, "m")[0]}
    assert items["backup/apps/b-backup"].severity is Severity.OK
    assert items["backup/apps/c-backup"].severity is Severity.CRIT


def test_late_backup_cronjob_follows_its_schedule_and_is_one_problem():
    from ttywall.plugins.kubernetes import KubernetesPlugin, evaluate

    cj = lambda n, sched, last: {"metadata": {"name": n, "namespace": "apps", "creationTimestamp": "2098-01-01T00:00:00Z"},
                                 "spec": {"schedule": sched}, "status": {"lastSuccessfulTime": last}}
    caches = {"cronjobs": {("apps", "weekly-backup"): cj("weekly-backup", "0 3 * * 0", "2098-12-26T03:00:00Z"),
                           ("apps", "daily-backup"): cj("daily-backup", "0 3 * * *", "2098-12-26T03:00:00Z"),
                           ("apps", "report"): cj("report", "0 3 * * *", "2098-12-26T03:00:00Z")}}
    now = ts_of("2099-01-01T12:00:00Z")  # 6.4 days after the last success of each
    items = {i.key: i for i in evaluate(caches, now, {"backup_cronjobs": ["apps/*-backup"]}, {}, "m")[0]}
    assert items["backup/apps/weekly-backup"].severity is Severity.OK  # within one week + 2h
    assert items["backup/apps/daily-backup"].severity is Severity.CRIT
    # a backup CronJob is one problem (its backup item), not also the generic "no success" CronJob problem
    assert "cronjob/apps/daily-backup" not in items and "cronjob/apps/weekly-backup" not in items
    assert items["cronjob/apps/report"].severity is Severity.WARN
    schema = KubernetesPlugin.config_schema["properties"]
    import re
    for key in ("backup_warn_age", "backup_crit_age"):
        pat = re.compile(schema[key]["pattern"])
        assert all(pat.match(v) for v in ("0", "26h", "90m", "2d", "3600"))
        assert not any(pat.match(v) for v in ("", "soon", "-1h"))
