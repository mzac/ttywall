"""Widget options of page boxes are checked against the widget's options_schema (writes refuse, loads warn)."""

from __future__ import annotations

import logging

import pytest

from ttywall.config import ConfigError, build_config
from ttywall.core.pageoptions import check_pages, clean_pages
from ttywall.settings import SettingsStore
from ttywall.settings.process import ProcessSettings

PLUGINS = [{"id": "adsb1", "type": "adsb", "url": "http://192.0.2.5:8080"}, {"id": "ha", "type": "homeassistant",
                                                                          "url": "http://192.0.2.6:8123"}]


def page(widget, **options):
    return {"p1": {"grid": {"cols": 4, "rows": 4}, "boxes": [{"widget": widget, "at": [0, 0, 4, 4], "options": options}]}}


def test_check_pages_names_page_box_option_and_allowed_values():
    types = {"adsb1": "adsb", "ha": "homeassistant"}
    bad = check_pages(page("adsb1.radar", list=False), types)
    assert len(bad) == 1
    for word in ("p1", "box 1", "adsb1.radar", "list", "auto", "right", "off"):
        assert word in bad[0]
    assert check_pages(page("adsb1.radar", list="off"), types) == []
    assert "unknown option" in check_pages(page("ha.tiles", colour="red"), types)[0]
    assert check_pages(page("ha.tiles", size="huge"), types)[0].count("auto") == 1
    assert check_pages(page("nosuch.tiles", x=1), types) == []  # an unknown source is another check's business


def open_store(tmp_path):
    return SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)), env={"TTYWALL_SECRET_KEY": "a" * 64})


def test_store_refuses_wrong_options_but_loads_old_ones(tmp_path, caplog):
    st = open_store(tmp_path)
    for p in PLUGINS:
        st.put_object("plugins", p["id"], p)
    with pytest.raises(ConfigError, match=r"page 'p1', box 1 \(adsb1.radar\).*list.*auto, right, off"):
        st.put_object("pages", "p1", page("adsb1.radar", list=False)["p1"])
    st.put_object("pages", "p1", page("adsb1.radar", list="off")["p1"])
    with pytest.raises(ConfigError, match="box 1"):
        st.import_document({"pages": page("ha.tiles", size="huge")}, dry_run=True)
    # a page stored before the check existed: loads, warns, the widget gets its default
    st.db.execute("UPDATE pages SET json=? WHERE id='p1'", ('{"grid": {"cols": 4, "rows": 4}, "boxes": [{"widget": '
                                                            '"adsb1.radar", "at": [0, 0, 4, 4], "options": '
                                                            '{"list": false, "range": 20}}]}',))
    with caplog.at_level(logging.WARNING):
        cfg = st.snapshot()
    assert cfg.pages["p1"]["boxes"][0]["options"] == {"range": 20, "list": "off"}
    assert "list" in caplog.text and "default" in caplog.text
    st.close()


def test_clean_pages_leaves_good_pages_alone():
    pages = page("ha.tiles", size="big")
    assert clean_pages(pages, {"ha": "homeassistant"}) == pages


def test_build_config_loads_a_file_with_a_wrong_option(caplog):
    data = {"plugins": PLUGINS, "pages": page("adsb1.radar", list=False)}
    with caplog.at_level(logging.WARNING):
        cfg = build_config(data)
    assert cfg.pages["p1"]["boxes"][0]["options"]["list"] == "off"  # YAML read the unquoted off as false
    assert "quotes" in check_pages(page("adsb1.radar", list=False), {"adsb1": "adsb"})[0]
    cfg = build_config({"plugins": PLUGINS, "pages": page("adsb1.radar", labels="nope")})
    assert "labels" not in cfg.pages["p1"]["boxes"][0]["options"]  # other wrong values: the default




def test_core_problems_and_messages_boxes_check_their_options():  # #72
    assert check_pages(page("problems", group="off", columns=2, collapse="auto"), {}) == []
    assert "allowed: 1, 2" in check_pages(page("problems", columns=3), {})[0]
    assert "unknown option" in check_pages(page("problems", colour="red"), {})[0]
    assert check_pages(page("messages", limit=5), {}) == []
    assert "from 1 to 50" in check_pages(page("messages", limit=99), {})[0]
    # loading: an unquoted YAML off becomes the word, a wrong one is dropped
    assert clean_pages(page("problems", group=False, columns=3), {})["p1"]["boxes"][0]["options"] == {"group": "off"}
