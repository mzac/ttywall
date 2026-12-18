"""Importing the SSH viewer module prints no "DSA is deprecated" warnings (asyncssh registers DSA at import time;
ttywall never uses DSA). They used to be about 8 lines in the log on every start."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_importing_the_ssh_module_prints_no_dsa_warning():
    r = subprocess.run([sys.executable, "-W", "default", "-c", "import ttywall.transport.sshd"], cwd=ROOT,
                       capture_output=True, text=True, env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    assert "DSA is deprecated" not in r.stderr
