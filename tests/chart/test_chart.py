"""Chart checks. With `helm` on PATH the chart is rendered; otherwise the templates are parsed directly."""
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts" / "ttywall"
READ_ONLY = {"get", "list", "watch"}
HELM = shutil.which("helm")


def load(p):
    return yaml.safe_load((CHART / p).read_text())


def helm_render(*values_files):
    cmd = [HELM, "template", "ttywall", str(CHART), "--namespace", "ttywall",
           "--set", "secretKey.existingSecret=ttywall-key", "--set", "adminPasswordSecret.existingSecret=ttywall-admin"]
    for v in values_files:
        cmd += ["-f", str(CHART / v)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def fallback_clusterrole(extra_resources, kubelet_stats=False):
    """Expand the one `range` in clusterrole.yaml by hand, apply the `rbac.kubeletStats` block and blank the
    remaining actions."""
    text = (CHART / "templates" / "clusterrole.yaml").read_text()
    k = re.search(r" *\{\{-? if \.Values\.rbac\.kubeletStats \}\}\n(.*?) *\{\{-? end \}\}\n", text, re.S)
    assert k, "rbac.kubeletStats block not found"
    text = text[: k.start()] + (k.group(1) if kubelet_stats else "") + text[k.end():]
    m = re.search(r"( *\{\{-? range \.Values\.rbac\.extraResources \}\}\n)(.*?)( *\{\{-? end \}\}\n)", text, re.S)
    assert m, "range over rbac.extraResources not found"
    body = "".join(
        m.group(2).replace("{{ toJson .apiGroups }}", json.dumps(e["apiGroups"]))
        .replace("{{ toJson .resources }}", json.dumps(e["resources"]))
        for e in extra_resources
    )
    text = text[: m.start()] + body + text[m.end():]
    text = re.sub(r"^\s*\{\{-?[^}]*\}\}\s*$\n?", "", text, flags=re.M)  # lines holding only an action
    text = re.sub(r"\{\{[^}]*\}\}", "x", text)
    return [d for d in yaml.safe_load_all(text) if d]


def check_rules(rules):
    assert rules, "ClusterRole has no rules"
    for r in rules:
        assert set(r["verbs"]) <= READ_ONLY, f"write verb in {r}"
        assert "*" not in r["verbs"]
        for res in r["resources"]:
            assert "*" not in res, f"wildcard resource in {r}"
            assert "secret" not in res.lower(), f"secrets in {r}"
        assert "*" not in r.get("apiGroups", []), f"wildcard group in {r}"
        assert "resourceNames" not in r or "*" not in r["resourceNames"]


def clusterrole_rules(docs):
    roles = [d for d in docs if d["kind"] == "ClusterRole"]
    assert len(roles) == 1 and roles[0]["metadata"]["name"].endswith("-reader")
    return roles[0]["rules"]


def test_clusterrole_default_values():
    extra = load("values.yaml")["rbac"]["extraResources"]
    docs = helm_render() if HELM else fallback_clusterrole(extra)
    rules = clusterrole_rules(docs)
    check_rules(rules)
    kinds = {k for r in rules for k in r["resources"]}
    assert {"nodes", "pods", "events", "deployments", "jobs", "persistentvolumeclaims"} <= kinds
    # optional metrics of the kubernetes plugin: metrics.k8s.io and the kubelet summary, GET only
    assert {"nodes", "pods"} <= {k for r in rules if "metrics.k8s.io" in r["apiGroups"] for k in r["resources"]}
    # nodes/proxy reaches the whole kubelet API (exec over a WebSocket is a get): never granted by default
    assert not [r for r in rules if "nodes/proxy" in r["resources"]]
    assert load("values.yaml")["rbac"]["kubeletStats"] is False


def test_clusterrole_kubelet_stats_opt_in(tmp_path):
    if HELM:
        f = tmp_path / "v.yaml"
        f.write_text("rbac: {kubeletStats: true}\n")
        cmd_docs = helm_render(str(f))
    else:
        cmd_docs = fallback_clusterrole(load("values.yaml")["rbac"]["extraResources"], kubelet_stats=True)
    rules = clusterrole_rules(cmd_docs)
    check_rules(rules)
    proxy = [r for r in rules if "nodes/proxy" in r["resources"]]
    assert len(proxy) == 1 and proxy[0]["verbs"] == ["get"] and proxy[0]["resources"] == ["nodes/proxy"]


def test_clusterrole_ci_values():
    extra = load("ci/ci-values.yaml")["rbac"]["extraResources"]
    docs = helm_render("ci/ci-values.yaml") if HELM else fallback_clusterrole(extra)
    rules = clusterrole_rules(docs)
    check_rules(rules)
    assert any("talos.dev" in r["apiGroups"] for r in rules)


def test_cnpg_extra_resources_pass_the_schema_and_the_checker():
    v = load("values.yaml")
    entry = {"apiGroups": ["postgresql.cnpg.io"], "resources": ["clusters"]}
    v["rbac"]["extraResources"] = [entry]
    jsonschema.validate(v, schema())
    rules = clusterrole_rules(fallback_clusterrole([entry]))
    check_rules(rules)
    assert any(r["apiGroups"] == ["postgresql.cnpg.io"] for r in rules)


def test_argocd_extra_resources_pass_the_schema_and_the_checker():
    v = load("values.yaml")
    entry = {"apiGroups": ["argoproj.io"], "resources": ["applications"]}
    v["rbac"]["extraResources"] = [entry]
    jsonschema.validate(v, schema())
    check_rules([{**entry, "verbs": ["get", "list", "watch"]}])
    rules = clusterrole_rules(fallback_clusterrole([entry]))
    check_rules(rules)
    assert any(r["apiGroups"] == ["argoproj.io"] for r in rules)


def test_longhorn_extra_resources_pass_the_schema_and_the_checker():
    v = load("values.yaml")
    entry = {"apiGroups": ["longhorn.io"], "resources": ["volumes", "nodes", "engines", "backups", "backupvolumes"]}
    v["rbac"]["extraResources"] = [entry]
    jsonschema.validate(v, schema())
    check_rules([{**entry, "verbs": ["get", "list", "watch"]}])
    docs = fallback_clusterrole([entry])
    rules = clusterrole_rules(docs)
    check_rules(rules)
    assert any(r["apiGroups"] == ["longhorn.io"] for r in rules)


def test_certmanager_extra_resources_pass_the_schema_and_the_checker():
    v = load("values.yaml")
    entry = {"apiGroups": ["cert-manager.io"], "resources": ["certificates"]}
    v["rbac"]["extraResources"] = [entry]
    jsonschema.validate(v, schema())
    rules = clusterrole_rules(fallback_clusterrole([entry]))
    check_rules(rules)
    assert any(r["apiGroups"] == ["cert-manager.io"] for r in rules)


@pytest.mark.parametrize("bad", [
    {"verbs": ["get", "create"], "resources": ["pods"], "apiGroups": [""]},
    {"verbs": ["get"], "resources": ["secrets"], "apiGroups": [""]},
    {"verbs": ["get"], "resources": ["*"], "apiGroups": [""]},
    {"verbs": ["get"], "resources": ["pods"], "apiGroups": ["*"]},
    {"verbs": ["*"], "resources": ["pods"], "apiGroups": [""]},
])
def test_rule_checker_catches_bad_rules(bad):
    with pytest.raises(AssertionError):
        check_rules([bad])


def schema():
    return json.loads((CHART / "values.schema.json").read_text())


def test_values_validate_against_schema():
    jsonschema.Draft7Validator.check_schema(schema())
    for f in ("values.yaml", "ci/ci-values.yaml"):
        jsonschema.validate(load(f), schema())


@pytest.mark.parametrize("extra", [
    {"apiGroups": [""], "resources": ["secrets"]},
    {"apiGroups": [""], "resources": ["*"]},
    {"apiGroups": ["*"], "resources": ["pods"]},
    {"apiGroups": [""], "resources": ["pods"], "verbs": ["delete"]},
])
def test_schema_rejects_dangerous_extra_rbac(extra):
    v = copy.deepcopy(load("values.yaml"))
    v["rbac"]["extraResources"] = [extra]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(v, schema())


def test_chart_has_no_secret_objects_and_no_secret_values():
    for p in (CHART / "templates").glob("*.yaml"):
        assert not re.search(r"^kind:\s*Secret\s*$", p.read_text(), re.M), f"{p.name} creates a Secret"
    assert re.search(r"(password|token)\s*:\s*\S", yaml.safe_dump(load("values.yaml")), re.I) is None


def test_deployment_hardening_static():
    text = (CHART / "templates" / "deployment.yaml").read_text()
    for needle in ("replicas: 1", "type: Recreate", "runAsNonRoot: true", "readOnlyRootFilesystem: true",
                   "allowPrivilegeEscalation: false", "drop: [ALL]", "type: RuntimeDefault",
                   "path: /livez", "path: /readyz", "mountPath: /tmp", "mountPath: /data",
                   "/secrets/%s", "emptyDir: {}"):
        assert needle in text, needle
    assert "subPath" not in text  # secret rotation needs whole-directory mounts
    # the display port is always published; the SSH viewer (and its host key Secret) only when asked for
    assert "{name: https, containerPort: 8443" in text
    assert "if $hostKeySecret" in text and "required" not in text.split("hostKeySecret :=")[1].split("\n")[0]


def test_services_static():
    disp = (CHART / "templates" / "service-display.yaml").read_text()
    http = (CHART / "templates" / "service-http.yaml").read_text()
    assert "type: {{ .Values.service.display.type }}" in disp and "targetPort: https" in disp
    assert "type: {{ .Values.service.http.type }}" in http
    assert "if .Values.sshHostKey.existingSecret" in (CHART / "templates" / "service-ssh.yaml").read_text()
    v = load("values.yaml")
    assert v["service"]["display"]["type"] == "LoadBalancer" and v["service"]["display"]["port"] == 8443
    assert v["service"]["http"]["type"] == "ClusterIP"
    assert v["config"] == {}  # the bootstrap file is optional
    assert v["sshHostKey"]["existingSecret"] == ""
    for k in ("serviceMonitor", "vmServiceScrape", "prometheusRule", "ingress", "httpRoute"):
        assert v[k]["enabled"] is False
    assert v["persistence"]["enabled"] is True  # the database lives in /data (M9)
    assert v["image"]["repository"] == "ghcr.io/mzac/ttywall"
    assert v["ingress"]["websocket"] is True


def test_secret_key_and_admin_password_are_required():
    text = (CHART / "templates" / "deployment.yaml").read_text()
    assert 'required "secretKey.existingSecret is required' in text
    assert 'required "adminPasswordSecret.existingSecret is required' in text
    assert "secretKeyRef" in text and "TTYWALL_SECRET_KEY" in text and "TTYWALL_ADMIN_PASSWORD" in text
    v = load("values.yaml")
    assert v["secretKey"]["existingSecret"] == "" and v["adminPasswordSecret"]["existingSecret"] == ""
    ci = load("ci/ci-values.yaml")
    assert ci["secretKey"]["existingSecret"] and ci["adminPasswordSecret"]["existingSecret"]


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_render_deployment():
    docs = helm_render("ci/ci-values.yaml")
    dep = next(d for d in docs if d["kind"] == "Deployment")
    spec = dep["spec"]
    assert spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
    c = spec["template"]["spec"]["containers"][0]
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    mounts = {m["mountPath"] for m in c["volumeMounts"]}
    assert {"/tmp", "/data", "/secrets/icinga", "/secrets/mqtt"} <= mounts
    assert {d["kind"] for d in docs} >= {"ServiceMonitor", "VMServiceScrape", "PersistentVolumeClaim", "Ingress", "HTTPRoute"}
    env = {e["name"]: e for e in c["env"]}
    assert env["TTYWALL_SECRET_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "ttywall-key"
    assert env["TTYWALL_ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "ttywall-admin"
    ing = next(d for d in docs if d["kind"] == "Ingress")
    assert ing["metadata"]["annotations"]["nginx.ingress.kubernetes.io/proxy-read-timeout"] == "3600"
    assert not any(d["kind"] == "Secret" for d in docs)
    psc = spec["template"]["spec"]["securityContext"]
    assert psc["runAsNonRoot"] is True and psc["seccompProfile"]["type"] == "RuntimeDefault"
    assert c["securityContext"]["allowPrivilegeEscalation"] is False and c["securityContext"]["capabilities"]["drop"] == ["ALL"]


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_refuses_to_render_without_its_secrets_and_defaults_to_a_pvc():
    base = [HELM, "template", "ttywall", str(CHART)]
    r = subprocess.run(base, capture_output=True, text=True)
    assert r.returncode != 0 and "secretKey.existingSecret is required" in r.stderr
    r = subprocess.run(base + ["--set", "secretKey.existingSecret=k"], capture_output=True, text=True)
    assert r.returncode != 0 and "adminPasswordSecret.existingSecret is required" in r.stderr
    docs = helm_render()  # values.yaml defaults plus the two Secrets
    kinds = [d["kind"] for d in docs]
    assert "PersistentVolumeClaim" in kinds and "ConfigMap" not in kinds and "Secret" not in kinds
    dep = next(d for d in docs if d["kind"] == "Deployment")
    vols = {v["name"]: v for v in dep["spec"]["template"]["spec"]["volumes"]}
    assert "persistentVolumeClaim" in vols["data"]
    assert dep["spec"]["template"]["metadata"].get("annotations", {}) is not None
    check_rules(clusterrole_rules(docs))


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_render_httproute():
    docs = helm_render("ci/ci-values.yaml")
    r = next(d for d in docs if d["kind"] == "HTTPRoute")
    assert r["apiVersion"] == "gateway.networking.k8s.io/v1"
    assert r["spec"]["parentRefs"] == [{"name": "shared-gateway", "namespace": "gateway-system"}]
    assert r["spec"]["hostnames"] == ["ttywall.example.com"]
    rule = r["spec"]["rules"][0]
    assert rule["matches"][0]["path"] == {"type": "PathPrefix", "value": "/"}
    assert rule["backendRefs"] == [{"name": "ttywall-http", "port": 8080}]
    assert rule["timeouts"] == {"request": "0s"}
    # off by default; on without a Gateway to attach to is refused
    assert not any(d["kind"] == "HTTPRoute" for d in helm_render())
    bad = subprocess.run([HELM, "template", "ttywall", str(CHART), "--set", "secretKey.existingSecret=k",
                          "--set", "adminPasswordSecret.existingSecret=a", "--set", "httpRoute.enabled=true"],
                         capture_output=True, text=True)
    assert bad.returncode != 0 and "httpRoute.parentRefs is required" in bad.stderr


def test_httproute_static():
    text = (CHART / "templates" / "httproute.yaml").read_text()
    assert "if .Values.httpRoute.enabled" in text and "gateway.networking.k8s.io/v1" in text
    assert "-http" in text and "fail" in text
    assert load("values.yaml")["httpRoute"]["enabled"] is False


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_metrics_token_from_an_existing_secret():
    docs = helm_render("ci/ci-values.yaml")
    dep = next(d for d in docs if d["kind"] == "Deployment")
    env = {e["name"]: e for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["TTYWALL_METRICS_TOKEN"]["valueFrom"]["secretKeyRef"] == {"name": "ttywall-metrics", "key": "token"}
    sm = next(d for d in docs if d["kind"] == "ServiceMonitor")
    assert sm["spec"]["endpoints"][0]["authorization"] == {
        "type": "Bearer", "credentials": {"name": "ttywall-metrics", "key": "token"}}
    vm = next(d for d in docs if d["kind"] == "VMServiceScrape")
    assert vm["spec"]["endpoints"][0]["bearerTokenSecret"] == {"name": "ttywall-metrics", "key": "token"}
    assert not any(d["kind"] == "Secret" for d in docs)
    # off by default
    plain = helm_render()
    dep = next(d for d in plain if d["kind"] == "Deployment")
    assert "TTYWALL_METRICS_TOKEN" not in {e["name"] for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_metrics_token_values_default_and_schema():
    v = load("values.yaml")
    assert v["metricsAuth"] == {"existingSecret": "", "key": "token"}
    assert load("ci/ci-values.yaml")["metricsAuth"]["existingSecret"]
    jsonschema.validate(v, json.loads((CHART / "values.schema.json").read_text()))


def test_backup_missing_alert_is_opt_out():
    text = (CHART / "templates" / "prometheusrule.yaml").read_text()
    assert "if .Values.prometheusRule.backupExpected" in text and "TtywallBackupMissing" in text
    assert "absent_over_time(ttywall_backup_last_success_timestamp_seconds" in text
    assert load("values.yaml")["prometheusRule"]["backupExpected"] is True


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_render_backup_missing_alert():
    def alerts(*extra):
        cmd = [HELM, "template", "ttywall", str(CHART), "--namespace", "mon", "--set", "secretKey.existingSecret=k",
               "--set", "adminPasswordSecret.existingSecret=a", "--set", "prometheusRule.enabled=true", *extra]
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
        rule = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "PrometheusRule")
        return {r["alert"]: r for r in rule["spec"]["groups"][0]["rules"]}
    assert "TtywallBackupMissing" not in alerts("--set", "prometheusRule.backupExpected=false")
    sel = '{job="ttywall-http", namespace="mon"}'
    r = alerts("--set", "prometheusRule.backupMaxAgeSeconds=3600")["TtywallBackupMissing"]
    assert r["expr"] == (f"absent_over_time(ttywall_backup_last_success_timestamp_seconds{sel}[3600s])"
                         f" and on(job, namespace) up{sel} == 1 and on(job, namespace) up{sel} offset 3600s == 1")
    assert r["for"] == "30m"


def test_clock_skew_alert_is_in_the_rule():
    text = (CHART / "templates" / "prometheusrule.yaml").read_text()
    assert "TtywallDisplayClockOff" in text and "abs(ttywall_display_clock_skew_seconds)" in text
    assert load("values.yaml")["prometheusRule"]["clockSkewSeconds"] == 60


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_render_clock_skew_alert():
    def alerts(*extra):
        cmd = [HELM, "template", "ttywall", str(CHART), "--namespace", "mon", "--set", "secretKey.existingSecret=k",
               "--set", "adminPasswordSecret.existingSecret=a", "--set", "prometheusRule.enabled=true", *extra]
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
        rule = next(d for d in yaml.safe_load_all(out) if d and d["kind"] == "PrometheusRule")
        return {r["alert"]: r for r in rule["spec"]["groups"][0]["rules"]}
    r = alerts()["TtywallDisplayClockOff"]
    assert r["expr"] == "abs(ttywall_display_clock_skew_seconds) > 60" and r["for"] == "10m"
    assert alerts("--set", "prometheusRule.clockSkewSeconds=300")["TtywallDisplayClockOff"]["expr"].endswith("> 300")
    off = alerts("--set", "prometheusRule.clockSkewSeconds=0")
    assert "TtywallDisplayClockOff" not in off and "TtywallMqttDisconnected" in off


def test_talos_sidecar_is_off_by_default_and_validated():
    v = load("values.yaml")
    assert v["talos"]["sidecar"]["enabled"] is False and v["talos"]["sidecar"]["existingSecret"] == ""
    jsonschema.validate(v, schema())
    v["talos"]["sidecar"].update(enabled=True, existingSecret="ttywall-talos", nodes=["192.0.2.11"])
    jsonschema.validate(v, schema())
    for bad in ({"nodes": ["a b"]}, {"endpoint": "-x"}, {"interval": 1}, {"surprise": 1}):
        w = copy.deepcopy(v)
        w["talos"]["sidecar"].update(bad)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(w, schema())


def test_talos_sidecar_template_is_hardened_and_holds_the_only_credential_mount():
    text = (CHART / "templates" / "deployment.yaml").read_text()
    side = text[text.index("name: talos-sidecar"):text.index("      volumes:")]
    for needle in ("readOnlyRootFilesystem: true", "allowPrivilegeEscalation: false", "drop: [ALL]",
                   "{name: talos-credential, mountPath: /secrets/talos, readOnly: true}",
                   'command: ["python", "-m", "ttywall", "talos-sidecar"]'):
        assert needle in side, needle
    main = text[:text.index("name: talos-sidecar")]
    assert "talos-credential" not in main  # the ttywall container never mounts the credential
    assert "{name: talos-summary, mountPath: /run/talos, readOnly: true}" in main
    assert "if $sidecar.enabled" in text and "subPath" not in text


@pytest.mark.skipif(not HELM, reason="helm not installed")
def test_helm_render_talos_sidecar():
    def render(*extra):
        cmd = [HELM, "template", "ttywall", str(CHART), "--set", "secretKey.existingSecret=k",
               "--set", "adminPasswordSecret.existingSecret=a", *extra]
        return next(d for d in yaml.safe_load_all(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
                    if d and d["kind"] == "Deployment")["spec"]["template"]["spec"]
    off = render()
    assert [c["name"] for c in off["containers"]] == ["ttywall"]
    on = render("--set", "talos.sidecar.enabled=true", "--set", "talos.sidecar.existingSecret=ttywall-talos",
                "--set", "talos.sidecar.nodes={192.0.2.11,192.0.2.12}")
    main, side = on["containers"]
    assert side["name"] == "talos-sidecar" and "--nodes=192.0.2.11,192.0.2.12" in side["args"]
    # the image has no ENTRYPOINT: the full command line, not only args (else the kubelet runs "talos-sidecar")
    assert side["command"] == ["python", "-m", "ttywall", "talos-sidecar"]
    assert side["securityContext"]["readOnlyRootFilesystem"] is True
    vols = {v["name"]: v for v in on["volumes"]}
    assert vols["talos-credential"]["secret"]["secretName"] == "ttywall-talos"
    assert not [m for m in main["volumeMounts"] if m["name"] == "talos-credential"]
    assert [m for m in main["volumeMounts"] if m["name"] == "talos-summary"][0]["readOnly"] is True
    # no existingSecret but the chart's Talos ServiceAccount: Talos writes its Secret under the same name
    sa = render("--set", "talos.sidecar.enabled=true", "--set", "talos.serviceAccount.create=true")
    assert {v["name"]: v for v in sa["volumes"]}["talos-credential"]["secret"]["secretName"] == "ttywall-talos"
    cmd = [HELM, "template", "ttywall", str(CHART), "--set", "secretKey.existingSecret=k",
           "--set", "adminPasswordSecret.existingSecret=a", "--set", "talos.sidecar.enabled=true"]
    assert subprocess.run(cmd, capture_output=True, text=True).returncode != 0  # no Secret at all: refused


@pytest.mark.skipif(not HELM, reason="needs helm")
def test_syslog_service_and_network_policy_are_off_by_default_and_render_when_on():
    plain = helm_render()
    assert not any(d["kind"] == "NetworkPolicy" or d["metadata"]["name"].endswith("-syslog") for d in plain)
    base = [HELM, "template", "ttywall", str(CHART), "--set", "secretKey.existingSecret=k",
            "--set", "adminPasswordSecret.existingSecret=a", "--set", "syslog.service.enabled=true",
            "--set", "syslog.service.tls=true", "--set", "syslog.networkPolicy.enabled=true"]
    out = subprocess.run(base + ["--set", "syslog.networkPolicy.from={192.0.2.0/24}"],
                         capture_output=True, text=True, check=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    svc = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"].endswith("-syslog"))
    assert [(p["protocol"], p["port"], p["targetPort"]) for p in svc["spec"]["ports"]] == [
        ("UDP", 514, "syslog-udp"), ("TCP", 514, "syslog-tcp"), ("TCP", 6514, "syslog-tls")]
    assert svc["spec"]["externalTrafficPolicy"] == "Local"
    dep = next(d for d in docs if d["kind"] == "Deployment")
    ports = {p["name"]: p["containerPort"] for p in dep["spec"]["template"]["spec"]["containers"][0]["ports"]}
    assert ports["syslog-udp"] == ports["syslog-tcp"] == 5514 and ports["syslog-tls"] == 6514
    np = next(d for d in docs if d["kind"] == "NetworkPolicy")["spec"]
    assert "from" not in np["ingress"][0] and {p["port"] for p in np["ingress"][0]["ports"]} == {"http", "https"}
    assert np["ingress"][1]["from"] == [{"ipBlock": {"cidr": "192.0.2.0/24"}}]
    # no sender list: refused instead of letting everybody in
    assert subprocess.run(base, capture_output=True, text=True).returncode != 0
