"""talos plugin against a fake talosctl executable (synthetic cluster only)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random

import jsonschema
import pytest

from tests.plugins.fakes.talosctl import CONFIG_MARKER, FakeTalos
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_for, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import talos as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.talos import ALLOWED_RESOURCES, ForbiddenCommand, TalosPlugin, build_argv, check_argv, parse_documents

CP1, CP2, W1 = "192.0.2.11", "192.0.2.12", "192.0.2.21"
NODES = [CP1, CP2, W1]


@pytest.fixture
def tal(dev_tmp):
    return FakeTalos(dev_tmp)


def mk(tal: FakeTalos, **config) -> Harness:
    cfg = {"talosconfig_path": str(tal.config), "binary": str(tal.script), "nodes": NODES, **config}
    return Harness(TalosPlugin(), cfg, {})


async def poll(tal: FakeTalos, **config):
    tal.save()
    h = mk(tal, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TalosPlugin.config_schema)
    validate_options(TalosPlugin, {"id": "t", "type": "talos", "talosconfig_path": "/run/secrets/talos/config",
                                   "nodes": ["192.0.2.11"], "vip": "192.0.2.10", "interval": 30})
    # a pasted talosconfig (secret) replaces the path; nodes may come from the file
    validate_options(TalosPlugin, {"id": "t", "type": "talos", "context": "lab"})
    for bad in ({"id": "t", "type": "talos", "nodes": "a"},
                {"id": "t", "type": "talos", "talosconfig_path": "/x", "nodes": ["a b"]},
                {"id": "t", "type": "talos", "talosconfig_path": "/x", "nodes": ["a"], "talosconfig": "clear secret"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TalosPlugin, bad)
    assert TalosPlugin.api == 1 and set(TalosPlugin.secrets) == {"talosconfig"}
    assert TalosPlugin.secrets_multiline == ("talosconfig",) and TalosPlugin.context_secret == "talosconfig"


# ---- the allow-list ----------------------------------------------------------------------------------------------


def good(resource: str = "machinestatus", node: str = CP1, ep: str | None = None) -> list[str]:
    return build_argv("talosctl", "/run/secrets/talos/config", node, resource, ep)


def test_allow_list_accepts_exactly_the_documented_reads():
    assert set(ALLOWED_RESOURCES) == {"machinestatus", "services", "members", "etcdmembers", "addressstatus",
                                      "volumestatus", "extensions"}
    for r in ALLOWED_RESOURCES:
        argv = good(r)
        assert argv == ["talosctl", "--talosconfig", "/run/secrets/talos/config", "--nodes", CP1, "get", r, "-o", "json"]
        check_argv(argv, "talosctl")
    check_argv(good("services", ep="192.0.2.30"), "talosctl")


MUTATING_AND_OTHER = [
    ["reboot"], ["shutdown"], ["reset"], ["reset", "--graceful=false"], ["upgrade", "--image", "x"], ["upgrade-k8s"],
    ["apply-config", "-f", "m.yaml"], ["patch", "machineconfig"], ["edit", "machineconfig"], ["bootstrap"],
    ["kubeconfig"], ["cluster", "destroy"], ["rollback"], ["wipe", "disk", "sda"], ["rotate-ca"], ["etcd", "snapshot", "x"],
    ["etcd", "remove-member", "x"], ["etcd", "forfeit-leadership"], ["service", "etcd", "stop"], ["service", "kubelet", "restart"],
    ["cp", "/etc/talos", "."], ["read", "/etc/kubernetes/admin.conf"], ["logs", "kubelet"], ["dmesg"], ["pcap"], ["mounts"],
    ["images"], ["get", "secrets", "-o", "json"], ["get", "machineconfig", "-o", "json"], ["get", "mc", "-o", "json"],
    ["get", "kubeletsecrets", "-o", "json"], ["get", "etcdsecrets", "-o", "json"], ["get", "services", "-o", "yaml"],
    ["get", "services"], ["get", "services", "-o", "json", "--watch"], ["get", "services", "-o", "json", "-w"],
    ["get", "services", "extra", "-o", "json"], ["get", "services,secrets", "-o", "json"], ["get", "-o", "json"],
    ["get", "SERVICES", "-o", "json"], ["get", "services ", "-o", "json"], ["--help"], ["version"], ["config", "add", "x"],
    ["-n", "x", "reboot"],
]


@pytest.mark.parametrize("tail", MUTATING_AND_OTHER)
def test_allow_list_rejects_every_other_command(tail):
    base = ["talosctl", "--talosconfig", "/c", "--nodes", CP1]
    for argv in (base + tail, ["talosctl"] + tail, ["talosctl", "--nodes", CP1] + tail):
        with pytest.raises(ForbiddenCommand):
            check_argv(argv, "talosctl")


@pytest.mark.parametrize("argv", [
    [], ["talosctl"], None, "talosctl get services",
    ["talosctl", "--talosconfig", "/c", "--nodes", "-evil", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", "a b", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", "a;reboot", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", "192.0.2.11\n", "get", "services", "-o", "json"],
    ["/bin/sh", "--talosconfig", "/c", "--nodes", CP1, "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", "", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "-x", "--nodes", CP1, "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "", "--nodes", CP1, "get", "services", "-o", "json"],
    ["talosctl", "--nodes", CP1, "--talosconfig", "/c", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "--endpoints", "-x", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "--endpoints", "a", "--endpoints", "b", "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "--context", "x", "get", "services", "-o", "json"],
    ["other", "--talosconfig", "/c", "--nodes", CP1, "get", "services", "-o", "json"],
    ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "get", "services", "-o", "json", "--cluster", "x"],
    ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "get", b"services", "-o", "json"],
])
def test_allow_list_rejects_malformed_shapes(argv):
    with pytest.raises(ForbiddenCommand):
        check_argv(argv, "talosctl")  # type: ignore[arg-type]


def test_allow_list_rejects_a_random_walk_of_commands():
    """Anything that is not one of the 7 x (with/without endpoint) shapes is refused, whatever the words are."""
    rng = random.Random(7)
    words = ["get", "services", "-o", "json", "reboot", "reset", "--nodes", CP1, "--talosconfig", "/c", "-w", "--help",
             "yaml", "secrets", "apply-config", "upgrade", "--endpoints", "x", "machinestatus", "kubeconfig"]
    accepted = 0
    for _ in range(20000):
        argv = ["talosctl"] + [rng.choice(words) for _ in range(rng.randint(0, 10))]
        try:
            check_argv(argv, "talosctl")
            accepted += 1
            assert argv[argv.index("get") + 1] in ALLOWED_RESOURCES and argv[-2:] == ["-o", "json"]
        except ForbiddenCommand:
            pass
    assert accepted < 20000  # (random words almost never form a valid command; the point is no mutating word passes)


async def test_the_plugin_never_runs_a_command_outside_the_allow_list(tal):
    await poll(tal, vip="192.0.2.10")
    calls = tal.calls()
    assert calls and tal.violations == []
    for c in calls:
        check_argv(["talosctl"] + c, "talosctl")
    assert {c[-3] for c in calls} <= set(ALLOWED_RESOURCES)


async def test_forbidden_command_is_not_executed_even_if_asked_to(tal):
    h = mk(tal)
    try:
        for res in ("secrets", "machineconfig", "reboot", "services,secrets", "--help"):
            with pytest.raises(ForbiddenCommand):
                await h.plugin._run(h.ctx, CP1, res)
        with pytest.raises(ForbiddenCommand):
            await h.plugin._run(h.ctx, "-evil", "services")
    finally:
        await h.sessions.close()
    assert tal.calls() == []  # nothing was ever started


def test_parse_documents_reads_concatenated_json():
    docs = parse_documents('{"a": 1}\n{\n  "b": 2\n}\n')
    assert docs == [{"a": 1}, {"b": 2}] and parse_documents("") == []
    with pytest.raises(ValueError):
        parse_documents("not json")
    with pytest.raises(ValueError):
        parse_documents("[1]")


# ---- healthy and each problem ------------------------------------------------------------------------------------


async def test_healthy(tal):
    snap = await poll(tal, vip="192.0.2.10")
    assert all(i.severity <= Severity.INFO for i in snap.items)
    k = by_key(snap)
    assert {f"node/{n}" for n in NODES} <= set(k) and k["vip/api"].detail == "held by 192.0.2.11"
    f = snap.facts
    assert f["nodes"] == 3 and f["nodes_reachable"] == 3 and f["etcd/members"] == 2
    assert f[f"node/{CP1}/version"] == "v1.9.1" and f[f"node/{CP1}/role"] == "controlplane" and f[f"node/{W1}/stage"] == "running"
    assert tal.violations == []


async def test_stage_not_running_and_not_ready_appear_and_clear(tal):
    tal.node(CP2)["stage"] = "upgrading"
    tal.node(W1)["ready"] = False
    k = by_key(await poll(tal))
    assert k[f"node/{CP2}"].severity is Severity.WARN and "upgrading" in k[f"node/{CP2}"].detail
    assert k[f"node/{W1}"].severity is Severity.WARN and "kubeletReady" in k[f"node/{W1}"].detail
    tal.node(CP2)["stage"], tal.node(W1)["ready"] = "running", True  # cleared
    assert all(i.severity is Severity.OK for i in (await poll(tal)).items if i.key.startswith("node/"))
    tal.node(CP2)["stage"] = "booting"
    assert by_key(await poll(tal, severity={"stage": "info"}))[f"node/{CP2}"].severity is Severity.INFO


async def test_unhealthy_and_stopped_services(tal):
    tal.node(CP1)["services"]["etcd"] = [True, False]
    tal.node(W1)["services"]["kubelet"] = [False, False]
    k = by_key(await poll(tal))
    assert k[f"service/{CP1}/etcd"].severity is Severity.WARN and k[f"service/{CP1}/etcd"].detail == "unhealthy"
    assert k[f"service/{W1}/kubelet"].detail == "not running"
    assert not any(i.key.startswith("service/") and "apid" in i.key for i in k.values())
    tal.node(CP1)["services"]["etcd"] = [True, True]
    tal.node(W1)["services"]["kubelet"] = [True, True]
    assert not [i for i in (await poll(tal)).items if i.key.startswith("service/")]  # cleared


async def test_etcd_member_missing(tal):
    tal.cluster["etcd"] = ["cp1"]
    k = by_key(await poll(tal))
    assert k["etcd/cp2"].severity is Severity.CRIT
    tal.cluster["etcd"] = ["cp1", "cp2"]
    assert not [i for i in (await poll(tal)).items if i.key.startswith("etcd/")]
    tal.cluster["etcd"] = []  # no control plane has an etcd member
    k = by_key(await poll(tal))
    assert k["etcd/cp1"].severity is Severity.CRIT and k["etcd/cp2"].severity is Severity.CRIT and "etcd/worker1" not in k


async def test_etcd_is_read_per_node_where_etcd_runs(tal):
    """EtcdMembers is a per-node resource (id "local"): it is asked of each control plane node, never of a worker,
    and a cluster without discovery (no members) is still checked through the nodes' etcd service."""
    await poll(tal)
    asked = sorted(c[3] for c in tal.calls() if c[-3] == "etcdmembers")
    assert asked == [CP1, CP2]
    tal.cluster["etcd"] = ["cp2"]
    tal.calls_path.unlink()
    tal.save()
    h = mk(tal)
    orig = h.plugin._run

    async def no_discovery(ctx, node, resource):
        return [] if resource == "members" else await orig(ctx, node, resource)

    h.plugin._run = no_discovery
    try:
        k = by_key(await h.plugin.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert k[f"etcd/{CP1}"].severity is Severity.CRIT and f"etcd/{CP2}" not in k


async def test_node_on_a_different_talos_version(tal):
    tal.node(W1)["version"] = "v1.9.0"
    k = by_key(await poll(tal))
    assert k[f"version/{W1}"].severity is Severity.WARN and "v1.9.0" in k[f"version/{W1}"].detail
    assert f"version/{CP1}" not in k
    tal.node(W1)["version"] = "v1.9.1"
    assert not [i for i in (await poll(tal)).items if i.key.startswith("version/")]


async def test_extensions_differ_between_nodes(tal):
    tal.node(CP2)["extensions"] = [["iscsi-tools", "v0.1.5"], ["util-linux-tools", "2.40.2"]]
    k = by_key(await poll(tal))
    assert k[f"extensions/{CP2}"].severity is Severity.WARN and f"extensions/{CP1}" not in k
    tal.node(CP2)["extensions"] = tal.node(CP1)["extensions"]
    assert not [i for i in (await poll(tal)).items if i.key.startswith("extensions/")]


async def test_volume_usage_and_failed_volumes(tal):
    tal.node(CP1)["volumes"]["EPHEMERAL"][2] = 90_000_000_000
    tal.node(CP2)["volumes"]["STATE"][0] = "failed"
    k = by_key(await poll(tal))
    assert k[f"volume/{CP1}/EPHEMERAL"].severity is Severity.WARN and "90%" in k[f"volume/{CP1}/EPHEMERAL"].detail
    assert k[f"volume/{CP2}/STATE"].detail == "volume failed"
    assert f"volume/{CP1}/STATE" not in k
    tal.node(CP1)["volumes"]["EPHEMERAL"][2] = 1
    tal.node(CP2)["volumes"]["STATE"][0] = "ready"
    assert not [i for i in (await poll(tal)).items if i.key.startswith("volume/")]
    assert by_key(await poll(tal, volume_warn=20)).get(f"volume/{CP2}/STATE") is not None  # the threshold is an option


async def test_api_vip_held_by_nobody(tal):
    tal.node(CP1)["addresses"] = ["192.0.2.11/24"]
    k = by_key(await poll(tal, vip="192.0.2.10"))
    assert k["vip/api"].severity is Severity.CRIT
    tal.node(CP2)["addresses"].append("192.0.2.10/32")  # failed over: fine
    assert by_key(await poll(tal, vip="192.0.2.10"))["vip/api"].detail == "held by 192.0.2.12"
    tal.node(CP2)["addresses"].pop()
    tal.node(W1)["down"] = True  # one node does not answer: we cannot tell, so unknown, not crit
    assert by_key(await poll(tal, vip="192.0.2.10"))["vip/api"].severity is Severity.UNKNOWN


async def test_one_unreachable_node_is_a_crit_item_all_unreachable_fails(tal):
    tal.node(W1)["down"] = True
    snap = await poll(tal)
    k = by_key(snap)
    assert k[f"node/{W1}"].severity is Severity.CRIT and "unreachable" in k[f"node/{W1}"].detail
    assert snap.facts[f"node/{W1}/reachable"] == 0 and snap.facts["nodes_reachable"] == 2
    tal.node(W1)["down"] = False
    assert by_key(await poll(tal))[f"node/{W1}"].severity is Severity.OK  # cleared
    for ip in NODES:
        tal.node(ip)["down"] = True
    with pytest.raises(ConnectionError, match="no Talos node answered"):
        await poll(tal)


# ---- errors ------------------------------------------------------------------------------------------------------


async def test_rejected_talosconfig_is_an_auth_error_without_the_secret(tal, caplog):
    caplog.set_level(logging.DEBUG)
    tal.config.write_text("marker-wrong-talosconfig-9999\n")
    with pytest.raises(AuthError) as e:
        await poll(tal)
    assert "marker-wrong-talosconfig-9999" not in str(e.value) + caplog.text
    assert "os:reader" in str(e.value)


async def test_scheduler_shows_auth_failed(tal, caplog):
    caplog.set_level(logging.DEBUG)
    tal.break_config()
    cfg = {"id": "tal", "type": "talos", "talosconfig_path": str(tal.config), "binary": str(tal.script), "nodes": NODES}
    async with scheduled(Clock(), cfg) as store:
        await wait_state(store, "tal", SourceState.AUTH_FAILED)
        assert "renewed-elsewhere" not in (store.view("tal").status.last_error or "") + caplog.text


async def test_unreachable_is_failed_with_old_data_and_its_age(tal):
    clock = Clock()
    cfg = {"id": "tal", "type": "talos", "talosconfig_path": str(tal.config), "binary": str(tal.script), "nodes": NODES,
           "interval": 0.1}
    async with scheduled(clock, cfg) as store:
        await wait_for(lambda: store.view("tal").facts.get("nodes_reachable") == 3)
        for ip in NODES:
            tal.node(ip)["down"] = True
        tal.save()
        await wait_state(store, "tal", SourceState.FAILED)
        v = store.view("tal")
        assert v.facts["nodes_reachable"] == 3 and v.items and "no Talos node answered" in (v.status.last_error or "")
        clock.advance(75)
        assert store.view("tal").age == pytest.approx(75, abs=5)


async def test_missing_config_file_and_missing_binary_are_failures_not_auth(tal):
    h = mk(tal, talosconfig_path=str(tal.dir / "nonexistent"))
    with pytest.raises(ValueError, match="not readable"):
        await h.plugin.poll(h.ctx)
    h = mk(tal, binary=str(tal.dir / "missing" / "talosctl"))
    with pytest.raises(ValueError, match="not found"):
        await h.plugin.poll(h.ctx)


async def test_the_binary_option_cannot_name_another_program(tal):
    """Which executable runs is not something the web form decides: only talosctl (by name or absolute path)."""
    base = {"id": "t", "type": "talos", "talosconfig_path": "/c", "nodes": [CP1]}
    for ok in ("talosctl", "/usr/local/bin/talosctl"):
        validate_options(TalosPlugin, {**base, "binary": ok})
    for bad in ("/bin/sh", "sh", "python3", "/usr/bin/talosctl2", "talosctl-evil", "../talosctl"):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TalosPlugin, {**base, "binary": bad})
    for bad in ("/bin/sh", "talosctl\n", str(tal.dir / "talosctl.sh")):
        h = mk(tal, binary=bad)
        try:
            with pytest.raises(ForbiddenCommand):
                await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
    assert tal.calls() == []
    for bad in ("-x", "a,b", "a b"):  # (a trailing newline passes a JSON Schema "$"; check_argv refuses it)
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TalosPlugin, {**base, "nodes": [bad]})


async def test_malformed_output_raises_nothing_invented(tal):
    for text in ("this is not json", "[1, 2]", "42"):
        tal.garbage = text
        with pytest.raises(ValueError, match="unexpected talosctl output"):
            await poll(tal)


async def test_a_hung_talosctl_is_killed_after_the_timeout(tal):
    tal.sleep = 5.0
    tal.save()
    h = mk(tal, command_timeout=2, nodes=[CP1])
    try:
        with pytest.raises(Exception) as e:
            await asyncio.wait_for(h.plugin.poll(h.ctx), 15)
    finally:
        await h.sessions.close()
    assert "unreachable" in str(e.value) or "no Talos node answered" in str(e.value) or "timed out" in str(e.value)


async def test_only_reads_and_the_config_content_never_leaks(tal, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-talosconfig-secret-4242"
    tal.config.write_text(marker + "\n")
    import tests.plugins.fakes.talosctl as F
    F.CONFIG_MARKER = marker
    try:
        tal.save()
        tal.node(W1)["services"]["kubelet"] = [False, False]
        h = mk(tal)
        try:
            snap = await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
    finally:
        F.CONFIG_MARKER = CONFIG_MARKER
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob  # the plugin never even reads the file
    assert tal.violations == [] and all(c[-4] == "get" for c in tal.calls())


async def test_test_method(tal):
    h = mk(tal)
    try:
        assert await h.plugin.test(h.ctx) == f"connected; {CP1} stage running"
    finally:
        await h.sessions.close()


async def test_extensions_are_read_only_every_nth_poll(tal):
    tal.save()
    h = mk(tal, slow_every=3)
    try:
        for _ in range(4):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    n_ext = sum(1 for c in tal.calls() if c[-3] == "extensions")
    assert n_ext == 2 * 3  # polls 1 and 4, three nodes each


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(tal):
    tal.node(CP2)["stage"] = "upgrading"
    tal.node(W1)["services"]["kubelet"] = [False, False]
    tal.node(W1)["down"] = False
    tal.node(CP1)["addresses"] = ["192.0.2.11/24"]
    tal.cluster["etcd"] = ["cp1"]
    return view_of(await poll(tal, vip="192.0.2.10"), now=1_800_000_000.0)


async def test_widget_golden_frames(tal):
    view = await _problem_view(tal)
    for name in ("nodes", "summary", "problems"):
        check_golden(f"talos_{name}", TalosPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(tal):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    tal.node(W1)["down"] = True
    healthy = view_of(await poll(tal), now=1_800_000_000.0)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in TalosPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


# ---- a pasted talosconfig (write-only secret) ---------------------------------------------------------------------


def pasted(extra_ctx: bool = True, marker: str = CONFIG_MARKER) -> str:
    import yaml

    ctxs = {"lab": {"endpoints": [CP1], "nodes": [CP1, W1], "ca": marker, "crt": "c", "key": "k"}}
    if extra_ctx:
        ctxs["other"] = {"endpoints": [CP2], "ca": marker, "crt": "c", "key": "k"}
    return yaml.safe_dump({"context": "lab", "contexts": ctxs})


def test_contexts_are_names_only():
    names, cur = TalosPlugin.contexts(pasted())
    assert names == ["lab", "other"] and cur == "lab"
    for bad in ("just text", "a: [", "contexts: {}", "- 1\n"):
        with pytest.raises(ValueError) as e:
            TalosPlugin.contexts(bad)
        assert "just text" not in str(e.value)


def test_check_secret_refuses_unusable_files():
    TalosPlugin.check_secret("talosconfig", pasted(), {})
    TalosPlugin.check_secret("talosconfig", pasted(), {"context": "other"})
    with pytest.raises(ValueError, match="no context"):
        TalosPlugin.check_secret("talosconfig", pasted(), {"context": "nope"})
    with pytest.raises(ValueError, match="not valid YAML"):
        TalosPlugin.check_secret("talosconfig", "a: [\n", {})


async def test_pasted_talosconfig_uses_a_private_temp_file_and_removes_it(tal, dev_tmp, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(dev_tmp))
    seen: list[tuple[int, int, bool]] = []
    real = T.TalosPlugin._talosctl

    async def spy(self, ctx, binary, config, node, resource):
        st, dst = os.stat(config), os.stat(os.path.dirname(config))
        seen.append((st.st_mode & 0o777, dst.st_mode & 0o777, config.startswith(str(dev_tmp))))
        return await real(self, ctx, binary, config, node, resource)

    monkeypatch.setattr(T.TalosPlugin, "_talosctl", spy)
    tal.save()
    h = Harness(TalosPlugin(), {"binary": str(tal.script), "context": "other"}, {"talosconfig": pasted()})
    try:
        snap = await h.plugin.poll(h.ctx)  # nodes: the context 'other' names only an endpoint
        assert {i.key for i in snap.items if i.key.startswith("node/")} == {"node/" + CP2}
        assert "connected" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()
    assert seen and all(m == (0o600, 0o700, True) for m in seen)
    assert not [p for p in dev_tmp.iterdir() if p.name.startswith("ttywall-talos-")]
    assert tal.violations == []


async def test_pasted_nodes_default_and_override(tal):
    tal.save()
    h = Harness(TalosPlugin(), {"binary": str(tal.script)}, {"talosconfig": pasted()})
    assert h.plugin._nodes(h.ctx) == [CP1, W1]  # the context's nodes
    h2 = Harness(TalosPlugin(), {"binary": str(tal.script), "nodes": [CP2]}, {"talosconfig": pasted()})
    assert h2.plugin._nodes(h2.ctx) == [CP2]
    h3 = Harness(TalosPlugin(), {"binary": str(tal.script)}, {})
    with pytest.raises(ValueError, match="no talosconfig"):
        h3.plugin._nodes(h3.ctx)
    await h.sessions.close(), await h2.sessions.close(), await h3.sessions.close()


async def test_rejected_pasted_talosconfig_is_auth_error_without_quoting_it(tal):
    tal.save()
    h = Harness(TalosPlugin(), {"binary": str(tal.script)}, {"talosconfig": pasted(marker="other-ca-leak-1234")})
    try:
        with pytest.raises(AuthError) as e:
            await h.plugin.poll(h.ctx)
        assert "leak-1234" not in str(e.value)
    finally:
        await h.sessions.close()


# ---- the sidecar and its summary file ----------------------------------------------------------------------------


async def write_summary(tal: FakeTalos, out, **over):
    """One sidecar round against the fake talosctl, written to ``out`` like `ttywall talos-sidecar --once`."""
    import time

    from ttywall.talos_sidecar import main

    tal.save()
    args = ["--talosconfig", str(tal.config), "--out", str(out), "--nodes", ",".join(NODES), "--binary", str(tal.script),
            "--once"]
    return await asyncio.to_thread(main, args)


async def read_snapshot(out, now=None, **config):
    h = Harness(TalosPlugin(*([lambda: now] if now else [])), {"summary_path": str(out), **config}, {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_sidecar_summary_gives_the_same_items_as_running_talosctl(tal, dev_tmp):
    out = dev_tmp / "summary.json"
    assert await write_summary(tal, out) == 0
    assert (out.stat().st_mode & 0o777) == 0o644
    direct = await poll(tal, vip="192.0.2.10")
    via = await read_snapshot(out, vip="192.0.2.10")
    assert {(i.key, i.severity) for i in via.items} == {(i.key, i.severity) for i in direct.items}
    assert CONFIG_MARKER not in out.read_text()
    calls_before = len(tal.calls())
    await read_snapshot(out)
    assert len(tal.calls()) == calls_before  # the server side runs no talosctl


async def test_summary_file_problems_are_failures(tal, dev_tmp):
    out = dev_tmp / "summary.json"
    with pytest.raises(ConnectionError):
        await read_snapshot(out)  # not written yet
    assert await write_summary(tal, out) == 0
    doc = json.loads(out.read_text())
    with pytest.raises(ConnectionError, match="old"):
        await read_snapshot(out, now=doc["generated"] + 500)
    out.write_text("{broken")
    with pytest.raises(ConnectionError):
        await read_snapshot(out)
    out.write_text(json.dumps({"format": 99}))
    with pytest.raises(ValueError, match="format"):
        await read_snapshot(out)


async def test_sidecar_writes_auth_and_unreachable_errors_and_the_server_maps_them(tal, dev_tmp):
    out = dev_tmp / "summary.json"
    tal.config.write_text("expired\n")
    assert await write_summary(tal, out) == 1
    assert json.loads(out.read_text())["error"]["kind"] == "auth"
    with pytest.raises(AuthError):
        await read_snapshot(out)
    tal.config.write_text(CONFIG_MARKER + "\n")
    for ip in NODES:
        tal.node(ip)["down"] = True
    assert await write_summary(tal, out) == 1
    assert json.loads(out.read_text())["error"]["kind"] == "failed"
    with pytest.raises(ConnectionError):
        await read_snapshot(out)


def test_summary_path_option_is_in_the_schema():
    validate_options(TalosPlugin, {"id": "t", "type": "talos", "summary_path": "/run/talos/summary.json"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(TalosPlugin, {"id": "t", "type": "talos", "summary_path": 3})
    for bad in ("relative/summary.json", "/run/talos/summary.yaml"):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TalosPlugin, {"id": "t", "type": "talos", "summary_path": bad})


async def test_summary_with_a_node_entry_that_is_not_a_mapping_fails_cleanly(tal, dev_tmp):
    out = dev_tmp / "summary.json"
    assert await write_summary(tal, out) == 0
    doc = json.loads(out.read_text())
    doc["data"][NODES[0]] = 3
    out.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="no nodes"):
        await read_snapshot(out)


async def test_sidecar_writes_an_unexpected_error_as_failed_instead_of_crashing():
    from ttywall.talos_sidecar import collect_once

    class Boom(TalosPlugin):
        async def gather_resources(self, nodes, run, slow, want_addr):
            raise KeyError("x")

    doc = await collect_once(Boom(), None, ["192.0.2.11"], 1.0)
    assert doc["error"]["kind"] == "failed" and "KeyError" in doc["error"]["message"] and "data" not in doc


def test_watch_argv_is_allow_listed():
    argv = build_argv("talosctl", "/c", CP1, "services", None, watch=True)
    assert argv[-5:] == ["get", "services", "--watch", "-o", "json"]
    build_argv("talosctl", "/c", CP1, "machinestatus", "192.0.2.5", watch=True)
    for res in ("members", "etcdmembers", "extensions", "addressstatus"):
        with pytest.raises(ForbiddenCommand):
            build_argv("talosctl", "/c", CP1, res, None, watch=True)
    for bad in (["talosctl", "--talosconfig", "/c", "--nodes", CP1, "get", "services", "--watch", "-w", "-o", "json"],
                ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "get", "--watch", "services", "-o", "json"],
                ["talosctl", "--talosconfig", "/c", "--nodes", CP1, "reboot", "services", "--watch", "-o", "json"]):
        with pytest.raises(ForbiddenCommand):
            check_argv(bad, "talosctl")


async def test_watch_wakes_the_poll(tal, monkeypatch):
    monkeypatch.setattr(T, "WATCH_GRACE", 0.0)
    monkeypatch.setattr(T, "WATCH_DEBOUNCE", 0.05)
    tal.save()
    h = mk(tal, watch=True, nodes=[CP1])
    h.ctx.interval = 300.0  # only a watch event can produce a second snapshot in time
    gen = h.plugin.collect(h.ctx)
    try:
        first = await asyncio.wait_for(gen.__anext__(), 20)
        assert by_key(first)[f"node/{CP1}"].severity is Severity.OK
        await asyncio.sleep(0.5)  # streams are up
        tal.node(CP1)["ready"] = False
        tal.save()
        second = await asyncio.wait_for(gen.__anext__(), 20)
        assert by_key(second)[f"node/{CP1}"].severity is not Severity.OK
    finally:
        await gen.aclose()
        await h.sessions.close()
    assert not tal.violations
    assert any("--watch" in c for c in tal.calls())


async def test_a_watch_that_keeps_failing_backs_off(monkeypatch):
    delays: list[float] = []

    async def fail(self, ctx, node, resource, wake):
        raise TalosctlError("node down")

    async def sleep(d):
        delays.append(d)
        if len(delays) >= 6:
            raise asyncio.CancelledError

    monkeypatch.setattr(T.TalosPlugin, "_watch_once", fail)
    monkeypatch.setattr(T.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await T.TalosPlugin()._watch(None, CP1, "services", asyncio.Event())
    assert delays == [20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
