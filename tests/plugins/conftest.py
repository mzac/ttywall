from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

DEV = Path(__file__).resolve().parents[2] / ".dev" / "test-tmp"


@pytest.fixture
def dev_tmp():
    """A scratch directory under .dev/ (never /tmp)."""
    d = DEV / uuid.uuid4().hex[:8]
    d.mkdir(parents=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)
