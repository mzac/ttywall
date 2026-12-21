"""M9 packaging checks that need no Docker, Helm or GitHub: the Home Assistant app entry and the workflows."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "deploy" / "homeassistant" / "ttywall"
WF = ROOT / ".github" / "workflows"

# keys the Home Assistant app linter rejects when they carry their default value
LINTER_DEFAULTS = {"panel_admin": True, "startup": "application", "boot": "auto", "hassio_role": "default",
                   "advanced": False, "stage": "stable", "ingress_port": 8099, "auth_api": False,
                   "homeassistant_api": False, "host_network": False, "apparmor": True}


def _png_size(p: Path) -> tuple[int, int]:
    head = p.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def test_app_entry_matches_the_project():
    cfg = yaml.safe_load((APP / "config.yaml").read_text())
    proj = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
    top = re.search(r"^## \[?([0-9][^\] \n]*)", (APP / "CHANGELOG.md").read_text(), re.M).group(1)
    assert cfg["version"] == proj == top
    assert cfg["slug"] == APP.name and cfg["image"] == "ghcr.io/mzac/ttywall" and "{arch}" not in cfg["image"]
    assert set(cfg["arch"]) == {"amd64", "aarch64"}
    assert cfg["ingress"] is True and cfg["ingress_port"] == 8080 and cfg["backup"] == "cold"
    assert cfg["ports"]["8443/tcp"] == 8443 and cfg["ports"]["2222/tcp"] is None
    assert "mqtt:want" in cfg["services"]
    for k, default in LINTER_DEFAULTS.items():
        assert cfg.get(k, object()) != default, f"{k} carries its default value (the app linter refuses it)"


def test_app_options_are_the_ones_the_server_reads():
    from ttywall.hamode import HaMode

    cfg = yaml.safe_load((APP / "config.yaml").read_text())
    assert set(cfg["options"]) == set(cfg["schema"]) == {"log_level", "log_format", "ha_admins", "homeassistant_via_supervisor"}
    m = HaMode(True, cfg["options"])
    assert m.log_level == "INFO" and m.log_format == "text" and m.admins == frozenset() and m.supervisor_proxy is False
    tr = yaml.safe_load((APP / "translations" / "en.yaml").read_text())
    assert set(tr["configuration"]) == set(cfg["schema"])
    assert set(tr["network"]) == set(cfg["ports"])
    docs = (APP / "DOCS.md").read_text()
    assert all(f"`{k}`" in docs for k in cfg["options"])


def test_app_images():
    assert _png_size(APP / "icon.png") == (128, 128)
    w, h = _png_size(APP / "logo.png")
    assert w <= 250 and h <= 100


def test_workflows_pin_actions_and_keep_permissions_small():
    for f in sorted(WF.glob("*.yml")):
        doc = yaml.safe_load(f.read_text())
        assert doc["permissions"] == {"contents": "read"}, f"{f.name}: top-level permissions must be read-only"
        for job_name, job in doc["jobs"].items():
            perms = job.get("permissions", {})
            extra = {k for k, v in perms.items() if v == "write"}
            # only the release job may write repository contents (it creates the release and uploads assets)
            # id-token (cosign keyless signing) only in the two publish jobs that sign
            allowed = {"packages"}
            if (f.name, job_name) == ("publish.yml", "release-assets"):
                allowed = {"packages", "contents", "id-token"}
            elif (f.name, job_name) == ("publish.yml", "image"):
                allowed = {"packages", "id-token"}
            assert extra <= allowed, f"{f.name}:{job_name} asks for {extra}"
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses:
                    assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", uses), f"{f.name}: {uses} is not pinned"
                if step.get("uses", "").startswith("actions/checkout"):
                    assert step["with"]["persist-credentials"] is False
                assert "secrets." not in str(step.get("run", "")), f"{f.name}: a secret in a run script"


def test_publish_builds_both_architectures():
    doc = yaml.safe_load((WF / "publish.yml").read_text())
    steps = doc["jobs"]["image"]["steps"]
    uses = [s.get("uses", "").split("@")[0] for s in steps]
    assert "docker/setup-qemu-action" in uses and "docker/setup-buildx-action" in uses
    build = next(s for s in steps if s.get("uses", "").startswith("docker/build-push-action"))
    assert set(build["with"]["platforms"].split(",")) == {"linux/amd64", "linux/arm64"}


def test_publish_pushes_the_chart_on_release_tags_only():
    doc = yaml.safe_load((WF / "publish.yml").read_text())
    job = doc["jobs"]["chart"]
    assert job["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert job["needs"] == "test"
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "appVersion" in runs and "${TAG#v}" in runs  # Chart.yaml must match the tag
    assert 'helm push .dist/ttywall-*.tgz "oci://ghcr.io/$owner/charts"' in runs
    assert "--password-stdin" in runs


def test_publish_attaches_the_installer_on_release_tags_only():
    doc = yaml.safe_load((WF / "publish.yml").read_text())
    job = doc["jobs"]["release-assets"]
    assert job["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert job["needs"] == "image"
    assert job["permissions"] == {"contents": "write", "packages": "read", "id-token": "write"}
    assert doc["jobs"]["image"]["outputs"]["digest"] == "${{ steps.push.outputs.digest }}"
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "__version__" in runs and "${TAG#v}" in runs  # the installer carries the package version
    assert "scripts/build-installer.py --out dist" in runs
    assert '"$IMAGE@$DIGEST"' in runs  # the image just pushed, not a moving tag
    for name in ("ttywall-client-install.sh", "ttywall-tty", "SHA256SUMS"):
        assert f"cmp .served/{name} dist/{name}" in runs
    assert "sha256sum -c SHA256SUMS" in runs
    assert "gh release upload" in runs and "dist/SHA256SUMS" in runs
    # checks run before the upload
    names = [s.get("name", "") for s in job["steps"]]
    assert names.index("The pushed image serves the same bytes at /client/*") < names.index("Attach to the GitHub release")


def test_app_yaml_fits_the_app_repository_yamllint():
    # mzac/ha-apps lints with line-length max 200 (its .yamllint.yml)
    for p in list(APP.glob("*.yaml")) + list((APP / "translations").glob("*.yaml")):
        for n, line in enumerate(p.read_text().splitlines(), 1):
            assert len(line) <= 200, f"{p.name}:{n} is {len(line)} characters"
