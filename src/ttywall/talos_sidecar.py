"""``ttywall talos-sidecar``: the container that holds the Talos credential (docs/plugins/talos.md, docs/kubernetes.md).

It reads the talosconfig (a mounted Secret), runs the same allow-listed read-only ``talosctl get`` calls as the
``talos`` plugin and writes the raw resource documents as one JSON file (atomically, mode 0644) into a directory
shared with the ttywall container (an emptyDir). The ttywall container mounts that directory read-only, reads the
file instead of running ``talosctl`` and never sees the talosconfig. The file holds only the allowed resources
(machine status, services, members, volumes, addresses, extensions): no secrets, no machine config, no logs.
It listens on no port and has no ttywall database, key or API.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ttywall.plugin_api import AuthError
from ttywall.plugins.talos import NODE_RE, SUMMARY_FORMAT, TalosctlError, TalosPlugin, parse_talosconfig


def _atomic_write(path: Path, doc: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".talos-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, separators=(",", ":"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _nodes_from_config(path: str) -> list[str]:
    doc = parse_talosconfig(Path(path).read_text("utf-8"))
    c = (doc.get("contexts") or {}).get(doc.get("context")) or {}
    nodes = [str(n) for n in (c.get("nodes") or c.get("endpoints") or [])]
    if not nodes or not all(NODE_RE.fullmatch(n) for n in nodes):
        raise ValueError("no nodes: pass --nodes, or use a talosconfig whose context names them")
    return nodes


async def collect_once(plugin: TalosPlugin, ctx: Any, nodes: list[str], now: float) -> dict[str, Any]:
    """One summary document; failures are written as ``error`` (the server turns them into a source state)."""
    doc: dict[str, Any] = {"format": SUMMARY_FORMAT, "generated": now}

    async def run(node: str, res: str) -> list[dict[str, Any]]:
        return await plugin._run(ctx, node, res)

    try:
        nodes_, data, members, etcd = await plugin.gather_resources(nodes, run, True, True)
    except AuthError as e:
        doc["error"] = {"kind": "auth", "message": str(e)}
    except (ConnectionError, ValueError, OSError, TalosctlError) as e:
        doc["error"] = {"kind": "failed", "message": str(e)[:200]}
    except Exception as e:  # anything else: still a summary (the server shows failed), never a crashed sidecar
        doc["error"] = {"kind": "failed", "message": f"the sidecar could not read the cluster ({type(e).__name__})"}
    else:
        doc.update(nodes=nodes_, data=data, members=members, etcd=etcd)
    return doc


async def serve(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    nodes = args.nodes or _nodes_from_config(args.talosconfig)
    config: dict[str, Any] = {"talosconfig_path": args.talosconfig, "binary": args.binary,
                              "command_timeout": args.timeout}
    if args.endpoint:
        config["endpoints"] = [args.endpoint]
    ctx = SimpleNamespace(config=config, secret=lambda _name: None)
    plugin = TalosPlugin()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (RuntimeError, NotImplementedError):  # not the main thread (tests)
            pass
    print(f"talos-sidecar: {len(nodes)} node(s), every {args.interval:g} s, writing {out}", flush=True)
    while not stop.is_set():
        started = time.time()
        doc = await collect_once(plugin, ctx, nodes, started)
        _atomic_write(out, doc)
        if "error" in doc:
            print(f"talos-sidecar: {doc['error']['kind']}: {doc['error']['message']}", file=sys.stderr, flush=True)
        if args.once:
            return 0 if "error" not in doc else 1
        try:
            await asyncio.wait_for(stop.wait(), max(1.0, args.interval - (time.time() - started)))
        except asyncio.TimeoutError:
            pass
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="ttywall talos-sidecar", description=__doc__.split("\n")[0])
    p.add_argument("--talosconfig", default=os.environ.get("TALOSCONFIG", "/secrets/talos/config"))
    p.add_argument("--out", default="/run/talos/summary.json")
    p.add_argument("--nodes", type=lambda s: [x for x in s.split(",") if x], default=[],
                   help="comma separated; default: the talosconfig's nodes")
    p.add_argument("--endpoint", default="")
    p.add_argument("--interval", type=float, default=30.0)
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--binary", default="talosctl")
    p.add_argument("--once", action="store_true", help="write one summary and exit (1 if it holds an error)")
    args = p.parse_args(argv)
    bad = [n for n in args.nodes + ([args.endpoint] if args.endpoint else []) if not NODE_RE.fullmatch(n)]
    if bad:
        p.error("a node or endpoint is not an address or host name")
    try:
        return asyncio.run(serve(args))
    except (ValueError, OSError) as e:
        print(f"talos-sidecar: {e}", file=sys.stderr)
        return 2
