"""A fake ``talosctl`` for the talos plugin tests.

``FakeTalos(dir)`` writes an executable script (``talosctl``) and a ``state.json`` next to it, from a synthetic cluster
(fixtures/talos_cluster.json). The script answers only the one command shape the plugin may use; it records every
call (argv) in ``calls.jsonl`` and flags anything else as a violation (exit 2) -- including any mutating command.
Output imitates ``talosctl get <resource> -o json``: one pretty-printed JSON document per resource, concatenated.
"""

from __future__ import annotations

import copy
import json
import stat
import sys
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "talos_cluster.json"
CONFIG_MARKER = "synthetic-talosconfig-valid"

SCRIPT = '''#!{python}
import json, sys, time
STATE = {state!r}
CALLS = {calls!r}
argv = sys.argv[1:]
st = json.load(open(STATE))
with open(CALLS, "a") as f:
    f.write(json.dumps(argv) + "\\n")
watch = "--watch" in argv
if watch:
    argv = [a for a in argv if a != "--watch"]
ok = (len(argv) in (8, 10) and argv[0] == "--talosconfig" and argv[2] == "--nodes"
      and argv[-4] == "get" and argv[-2:] == ["-o", "json"])
if not ok:
    sys.stderr.write("fake talosctl: refusing a command that is not 'get <resource> -o json'\\n")
    sys.exit(2)
cfg, node, res = argv[1], argv[3], argv[-3]
if st.get("sleep"):
    time.sleep(st["sleep"])
if st["config_marker"] not in open(cfg).read():
    sys.stderr.write("rpc error: code = Unauthenticated desc = certificate has expired\\n")
    sys.exit(1)
n = st["nodes"].get(node)
if n is None or n.get("down"):
    sys.stderr.write("error constructing client: rpc error: code = Unavailable desc = connection error: dial tcp " + node + ":50000: connect: connection refused\\n")
    sys.exit(1)
if st.get("garbage"):
    sys.stdout.write(st["garbage"])
    sys.exit(0)
docs = st["resources"][node].get(res, [])
for d in docs:
    sys.stdout.write(json.dumps({{"node": node, **d}}, indent=2) + "\\n")
if watch:
    sys.stdout.flush()
    import os
    last = os.path.getmtime(STATE)
    while True:
        time.sleep(0.05)
        m = os.path.getmtime(STATE)
        if m != last:
            last = m
            st = json.load(open(STATE))
            for d in st["resources"][node].get(res, []):
                sys.stdout.write(json.dumps({{"node": node, "event_type": "UPDATED", **d}}, indent=2) + "\\n")
            sys.stdout.flush()
'''


class FakeTalos:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.script = self.dir / "talosctl"
        self.config = self.dir / "talosconfig"
        self.state_path = self.dir / "state.json"
        self.calls_path = self.dir / "calls.jsonl"
        self.cluster: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.sleep = 0.0
        self.garbage: str | None = None  # print this instead of the resources
        self.config.write_text(CONFIG_MARKER + "\n")
        self.script.write_text(SCRIPT.format(python=sys.executable, state=str(self.state_path), calls=str(self.calls_path)))
        self.script.chmod(self.script.stat().st_mode | stat.S_IXUSR)
        self.save()

    # -- test controls --
    def node(self, ip: str) -> dict[str, Any]:
        return self.cluster["nodes"][ip]

    def save(self) -> None:
        self.state_path.write_text(json.dumps({"config_marker": CONFIG_MARKER, "sleep": self.sleep, "garbage": self.garbage,
                                               "nodes": self.cluster["nodes"], "resources": self._resources()}))

    def calls(self) -> list[list[str]]:
        return [json.loads(l) for l in self.calls_path.read_text().splitlines()] if self.calls_path.exists() else []

    @property
    def violations(self) -> list[list[str]]:
        def ok(c: list[str]) -> bool:
            plain = [x for x in c if x != "--watch"]
            return len(c) - len(plain) <= 1 and len(plain) in (8, 10) and plain[-4] == "get" and c[-2:] == ["-o", "json"]
        return [c for c in self.calls() if not ok(c)]

    def break_config(self) -> None:
        self.config.write_text("renewed-elsewhere\n")

    # -- the synthetic cluster as COSI resources --
    def _members(self) -> list[dict[str, Any]]:
        return [{"metadata": {"id": n["hostname"], "type": "Members.cluster.talos.dev"},
                 "spec": {"hostname": n["hostname"], "machineType": n["role"], "addresses": [a.split("/")[0] for a in n["addresses"]
                                                                                              if not a.endswith("/32")],
                          "operatingSystem": f"Talos ({n['version']})"}} for n in self.cluster["nodes"].values()]

    def _resources(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        out: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for ip, n in self.cluster["nodes"].items():
            unmet = [] if n["ready"] else [{"name": "kubeletReady", "reason": "kubelet is not ready"}]
            out[ip] = {
                "machinestatus": [{"metadata": {"id": "machine"}, "spec": {"stage": n["stage"], "status": {
                    "ready": n["ready"], "unmetConditions": unmet}}}],
                "services": [{"metadata": {"id": k}, "spec": {"running": v[0], "healthy": v[1], "unknown": False}}
                             for k, v in n["services"].items()],
                "volumestatus": [{"metadata": {"id": k}, "spec": {"phase": v[0], "size": v[1], "used": v[2]}}
                                 for k, v in n["volumes"].items()],
                "extensions": [{"metadata": {"id": name}, "spec": {"metadata": {"name": name, "version": ver}}}
                               for name, ver in n["extensions"]],
                "addressstatus": [{"metadata": {"id": f"eth0/{a}"}, "spec": {"address": a, "linkName": "eth0"}}
                                  for a in n["addresses"]],
                "members": self._members(),
                # per node, like Talos: id "local" and the node's own etcd member id, or nothing on a node without one
                "etcdmembers": ([{"metadata": {"id": "local", "type": "EtcdMembers.etcd.talos.dev"},
                                  "spec": {"memberID": f"{abs(hash(n['hostname'])) % 2**63:016x}"}}]
                                if n["role"] == "controlplane" and n["hostname"] in self.cluster["etcd"] else []),
            }
        return copy.deepcopy(out)
