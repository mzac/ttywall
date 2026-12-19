from pathlib import Path

import yaml

from ttywall.config import load_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads():
    cfg = load_config(ROOT / "examples" / "config.example.yaml")
    assert "desk-1" in cfg.displays and cfg.plugins


def test_dev_config_loads():
    # The bootstrap file holds only the server section (nothing locked in the web interface);
    # the demo content is imported once from demo.yaml as ordinary settings.
    cfg = load_config(ROOT / "deploy" / "dev" / "ttywall.yaml")
    assert not cfg.displays and not cfg.plugins
    demo = load_config(ROOT / "deploy" / "dev" / "demo.yaml")
    assert "view" in demo.displays and demo.plugins


def test_ha_automations_parse():
    data = yaml.safe_load((ROOT / "examples" / "ha-automations.yaml").read_text())
    assert isinstance(data, list) and all("alias" in a and "actions" in a for a in data)
