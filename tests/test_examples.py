from pathlib import Path

import yaml

from ttywall.config import load_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads():
    cfg = load_config(ROOT / "examples" / "config.example.yaml")
    assert "desk-1" in cfg.displays and cfg.plugins


def test_dev_config_loads():
    cfg = load_config(ROOT / "deploy" / "dev" / "ttywall.yaml")
    assert "view" in cfg.displays


def test_ha_automations_parse():
    data = yaml.safe_load((ROOT / "examples" / "ha-automations.yaml").read_text())
    assert isinstance(data, list) and all("alias" in a and "actions" in a for a in data)
