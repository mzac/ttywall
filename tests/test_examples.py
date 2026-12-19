import pytest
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


def _example_dashboards():
    return sorted((ROOT / "examples" / "dashboards").glob("*.yaml"))


def test_example_dashboards_exist():
    assert {p.stem for p in _example_dashboards()} >= {"overview", "kubernetes", "network", "quiet"}


@pytest.mark.parametrize("path", _example_dashboards(), ids=lambda p: p.stem)
def test_example_dashboard_imports_dry_run(path, tmp_path):
    from ttywall.settings.store import SettingsStore
    from ttywall.settings.process import ProcessSettings

    data = yaml.safe_load(path.read_text())
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)), env={})
    rep = st.import_document(data, dry_run=True)
    assert rep.added and not rep.skipped
    assert any(a.startswith("pages/example-") for a in rep.added)
    assert any(a.startswith("dashboards/example-") for a in rep.added)
    # a dry run changes nothing
    assert not st.list_objects("pages")


CORE_WIDGETS = {"problems", "value", "note", "strip", "qr", "messages"}


@pytest.mark.parametrize("path", _example_dashboards(), ids=lambda p: p.stem)
def test_example_dashboard_widgets_exist_and_fit(path):
    from ttywall.plugins.base import load_registry

    data = yaml.safe_load(path.read_text())
    types = {p["id"]: p["type"] for p in data["plugins"]}
    reg = load_registry(())
    for name, page in data["pages"].items():
        cols, rows = page["grid"]["cols"], page["grid"]["rows"]
        taken = set()
        for b in page["boxes"]:
            w = b["widget"]
            if w not in CORE_WIDGETS:
                inst, _, wn = w.partition(".")
                assert wn in reg.get(types[inst]).widgets, f"{name}: {w}"
            x, y, bw, bh = b["at"]
            assert x + bw <= cols and y + bh <= rows, f"{name}: {w} outside the grid"
            cells = {(i, j) for i in range(x, x + bw) for j in range(y, y + bh)}
            assert not cells & taken, f"{name}: {w} overlaps"
            taken |= cells
