"""Privilege drop (docs/architecture.md 3.8). The image has no ``USER`` line: started as root (Home Assistant
Supervisor, plain ``docker run``) the process creates and chowns the data directory, then drops to uid/gid
10001 before it opens any socket or file of its own. Started as a non-root user (Kubernetes
``runAsNonRoot``, ``docker run --user``, rootless Docker) it only checks that it can write the data directory.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Mapping

from ttywall import hamode

log = logging.getLogger("ttywall.entrypoint")

UID = GID = 10001
DEFAULT_DATA_DIR = "/data"


def data_dir(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return env.get("TTYWALL_DATA_DIR") or DEFAULT_DATA_DIR


def _chown_tree(root: str, uid: int, gid: int) -> int:
    """chown what is not already ours (a restored backup, files the Supervisor made as root). Symlinks are
    never followed. Returns how many entries changed."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [""] + dirnames + filenames:
            p = os.path.join(dirpath, name) if name else dirpath
            try:
                st = os.lstat(p)
                if st.st_uid != uid or st.st_gid != gid:
                    os.lchown(p, uid, gid)
                    n += 1
            except OSError:
                pass
    return n


def prepare_as_root(env: Mapping[str, str] | None = None, uid: int = UID, gid: int = GID) -> None:
    """Make the data directory usable by ``uid`` (called as root, before the drop)."""
    d = data_dir(env)
    os.makedirs(d, mode=0o750, exist_ok=True)
    n = _chown_tree(d, uid, gid)
    if os.path.isdir(d):
        os.chmod(d, 0o750)
    if n:
        log.info("data directory %s: ownership of %d entries set to %d:%d", d, n, uid, gid)


def drop_privileges(uid: int = UID, gid: int = GID) -> None:
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() == 0 or os.geteuid() == 0:  # pragma: no cover (must be impossible)
        raise RuntimeError("could not drop root privileges")
    os.environ["HOME"] = os.environ.get("HOME") or "/tmp"


def check_data_dir(env: Mapping[str, str] | None = None) -> None:
    d = data_dir(env)
    if os.path.isdir(d) and not os.access(d, os.W_OK):
        print(f"ttywall: the data directory {d} is not writable by uid {os.getuid()}: mount a writable volume "
              f"there (or start the container as root so that it can fix the ownership, or set fsGroup)",
              file=sys.stderr)


def run_entrypoint() -> None:
    """Called first thing by ``python -m ttywall`` when it is the server."""
    mode = hamode.load()  # options are read while still root
    if os.geteuid() == 0 and hasattr(os, "setuid"):
        if os.environ.get("TTYWALL_NO_DROP", "").lower() in ("1", "true", "yes"):
            return  # tests and development only
        if mode.enabled and "TTYWALL_PLUGIN_DIRS" not in os.environ and os.path.isdir(hamode.HA_PLUGIN_DIR):
            os.environ["TTYWALL_PLUGIN_DIRS"] = hamode.HA_PLUGIN_DIR
        try:
            prepare_as_root()
        except OSError as e:
            print(f"ttywall: cannot prepare {data_dir()}: {e.strerror}", file=sys.stderr)
            raise SystemExit(2) from None
        drop_privileges()
    else:
        check_data_dir()
        if mode.enabled and "TTYWALL_PLUGIN_DIRS" not in os.environ and os.path.isdir(hamode.HA_PLUGIN_DIR):
            os.environ["TTYWALL_PLUGIN_DIRS"] = hamode.HA_PLUGIN_DIR
