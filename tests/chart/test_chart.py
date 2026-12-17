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
    cmd = [HELM, "template", "ttywall", str(CHART), "--namespace", "ttywall"]
    for v in values_files:
        cmd += ["-f", str(CHART / v)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def fallback_clusterrole(extra_resources):
    """Expand the one `range` in clusterrole.yaml by hand and blank the remaining actions."""
    text = (CHART / "templates" / "clusterrole.yaml").read_text()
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


def test_clusterrole_ci_values():
    extra = load("ci/ci-values.yaml")["rbac"]["extraResources"]
    docs = helm_render("ci/ci-values.yaml") if HELM else fallback_clusterrole(extra)
    rules = clusterrole_rules(docs)
    check_rules(rules)
    assert any("talos.dev" in r["apiGroups"] for r in rules)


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
    assert v["config"]["server"]["https"]["listen"] == "0.0.0.0:8443" and "ssh" not in v["config"]["server"]
    assert v["sshHostKey"]["existingSecret"] == ""
    for k in ("serviceMonitor", "vmServiceScrape", "prometheusRule", "ingress", "persistence"):
        assert v[k]["enabled"] is False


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
    assert {d["kind"] for d in docs} >= {"ServiceMonitor", "VMServiceScrape", "PersistentVolumeClaim"}
