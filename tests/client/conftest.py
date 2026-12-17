import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "client" / "ttywall-tty"


@pytest.fixture(scope="session")
def tt():
    loader = importlib.machinery.SourceFileLoader("ttywall_tty", str(PATH))
    spec = importlib.util.spec_from_loader("ttywall_tty", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ttywall_tty"] = mod
    loader.exec_module(mod)
    return mod
