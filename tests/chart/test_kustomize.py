"""The plain Kubernetes manifests in deploy/kubernetes (kustomize) follow the same rules as the chart."""
from pathlib import Path

import yaml

from tests.chart.test_chart import check_rules

K = Path(__file__).resolve().parents[2] / "deploy" / "kubernetes"


def docs(name):
    return [d for d in yaml.safe_load_all((K / name).read_text()) if d]


def test_kustomization_lists_existing_files_and_no_secret():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert k["resources"] and all((K / r).is_file() for r in k["resources"])
    for p in K.glob("*.yaml"):
        for d in docs(p.name):
            assert d.get("kind") != "Secret", f"{p.name} contains a Secret"


def test_rbac_is_read_only_without_secrets():
    role = next(d for d in docs("rbac.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert not [r for r in role["rules"] if "nodes/proxy" in r["resources"]]


def test_kubelet_stats_rbac_is_opt_in_and_get_only():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert "rbac-kubelet-stats.yaml" not in k["resources"]
    role = next(d for d in docs("rbac-kubelet-stats.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert role["rules"] == [{"apiGroups": [""], "resources": ["nodes/proxy"], "verbs": ["get"]}]


def test_argocd_rbac_is_opt_in_and_read_only():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert "rbac-argocd.yaml" not in k["resources"]
    role = next(d for d in docs("rbac-argocd.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert role["rules"] == [{"apiGroups": ["argoproj.io"], "resources": ["applications"], "verbs": ["get", "list"]}]


def test_cnpg_rbac_is_opt_in_and_read_only():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert "rbac-cnpg.yaml" not in k["resources"]
    role = next(d for d in docs("rbac-cnpg.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert role["rules"] == [{"apiGroups": ["postgresql.cnpg.io"], "resources": ["clusters"], "verbs": ["get", "list"]}]


def test_longhorn_rbac_is_opt_in_and_read_only():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert "rbac-longhorn.yaml" not in k["resources"]
    role = next(d for d in docs("rbac-longhorn.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert [r["apiGroups"] for r in role["rules"]] == [["longhorn.io"]]


def test_certmanager_rbac_is_opt_in_and_read_only():
    k = yaml.safe_load((K / "kustomization.yaml").read_text())
    assert "rbac-certmanager.yaml" not in k["resources"]
    role = next(d for d in docs("rbac-certmanager.yaml") if d["kind"] == "ClusterRole")
    check_rules(role["rules"])
    assert [(r["apiGroups"], r["resources"]) for r in role["rules"]] == [(["cert-manager.io"], ["certificates"])]


def test_deployment_meets_pod_security_restricted():
    dep = docs("deployment.yaml")[0]
    spec = dep["spec"]
    assert spec["replicas"] == 1 and spec["strategy"]["type"] == "Recreate"
    pod = spec["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    c = pod["containers"][0]
    assert c["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]}}
    env = {e["name"]: e for e in c["env"]}
    assert "secretKeyRef" in env["TTYWALL_SECRET_KEY"]["valueFrom"] and "secretKeyRef" in env["TTYWALL_ADMIN_PASSWORD"]["valueFrom"]
    assert {m["mountPath"] for m in c["volumeMounts"]} == {"/tmp", "/data"}
    assert {p["containerPort"] for p in c["ports"]} == {8080, 8443}
    assert any("persistentVolumeClaim" in v for v in pod["volumes"])


def test_httproute_is_optional_and_matches_the_chart():
    text = (K / "kustomization.yaml").read_text()
    k = yaml.safe_load(text)
    assert "httproute.yaml" not in k["resources"] and "# - httproute.yaml" in text
    route = docs("httproute.yaml")[0]
    assert route["kind"] == "HTTPRoute" and route["apiVersion"] == "gateway.networking.k8s.io/v1"
    assert route["spec"]["parentRefs"] and route["spec"]["hostnames"] == ["ttywall.example.com"]
    rule = route["spec"]["rules"][0]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/"}}]
    assert rule["timeouts"] == {"request": "0s"}
    ref = rule["backendRefs"][0]
    svc = docs("service-http.yaml")[0]
    assert ref["name"] == svc["metadata"]["name"] and ref["port"] == svc["spec"]["ports"][0]["port"]
