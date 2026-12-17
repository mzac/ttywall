import configparser
import shutil
import subprocess
from pathlib import Path

import pytest

PI = Path(__file__).resolve().parents[2] / "pi"


def test_unit_file_fields():
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read(PI / "ttywall-display.service")
    svc = cp["Service"]
    assert svc["TTYPath"] == "/dev/tty1" and svc["StandardInput"] == "tty"
    assert svc["WatchdogSec"] == "30" and svc["Type"] == "notify" and svc["Restart"] == "always"
    assert "ttywall-tty" in svc["ExecStart"]
    assert "getty@tty1.service" in cp["Unit"]["Conflicts"]


def test_setup_script_syntax_and_idempotence_markers():
    sh = shutil.which("sh")
    assert subprocess.run([sh, "-n", str(PI / "setup.sh")]).returncode == 0
    text = (PI / "setup.sh").read_text()
    assert "if [ ! -f \"$CONF_DIR/id_ed25519\" ]" in text  # never overwrite the key


def test_client_is_stdlib_only(tt):
    import ast

    tree = ast.parse((PI / "ttywall-tty").read_text())
    import sys

    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}, mods
