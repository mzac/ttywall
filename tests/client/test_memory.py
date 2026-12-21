"""Display client memory (#656, docs/architecture.md M8): what the process holds after start, as a regression bound
(measured on the CI runner's CPython, not on a Pi: the bound is generous, the numbers are in the docs)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "client" / "ttywall-tty"

PROBE = """
import importlib.machinery, importlib.util, sys
l = importlib.machinery.SourceFileLoader("t", sys.argv[1]); s = importlib.util.spec_from_loader("t", l)
m = importlib.util.module_from_spec(s); sys.modules["t"] = m; l.exec_module(m)
print(next(int(x.split()[1]) for x in open("/proc/self/status") if x.startswith("RssAnon")))
"""


def test_the_client_after_import_stays_under_the_bound():
    if not Path("/proc/self/status").exists():
        pytest.skip("needs /proc (Linux)")
    out = subprocess.run([sys.executable, "-I", "-c", PROBE, str(PATH)], capture_output=True, text=True, check=True)
    anon_kb = int(out.stdout.strip())
    assert anon_kb < 24_000, f"RssAnon {anon_kb} kB after import (interpreter + asyncio + ssl is about 12 MB)"
