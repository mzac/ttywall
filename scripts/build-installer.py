#!/usr/bin/env python3
"""Build the display client installer (``ttywall-client-install.sh``) and its checksums.

    scripts/build-installer.py [--out DIR]     default: dist/

The same function (``ttywall.web.clientpack.build_installer``) is what the server serves at
``/client/install.sh``, so the release asset and the served file are byte-identical.
"""
import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ttywall import __version__  # noqa: E402
from ttywall.web.clientpack import build_installer  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "dist"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    script = build_installer(ROOT / "client")
    tty = (ROOT / "client" / "ttywall-tty").read_bytes()
    (out / "ttywall-client-install.sh").write_bytes(script)
    (out / "ttywall-tty").write_bytes(tty)
    sums = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in
                   (("ttywall-client-install.sh", script), ("ttywall-tty", tty)))
    (out / "SHA256SUMS").write_text(sums)
    print(f"ttywall {__version__}: wrote {out}/ttywall-client-install.sh, ttywall-tty, SHA256SUMS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
