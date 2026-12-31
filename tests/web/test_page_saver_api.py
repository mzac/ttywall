"""A page as screensaver (#905) in the API, MQTT, page usage and rename. Synthetic data only."""
from __future__ import annotations

import pytest

from tests.web.test_m11 import call, wenv  # noqa: F401 - the fixture
from ttywall.web.api_layout import page_usage


async def test_setting_command_preview_usage_and_rename(wenv):  # noqa: F811
    e = wenv
    assert (await call(e, "put", "pages/quiet", {"boxes": []}))[0] in (200, 201)
    row, _ = e.ctx.displays.create("wall-p", actor="t")
    url = f"displays/{row.id}/assignment"
    st, d = await call(e, "put", url, {"screensaver": {"style": "page:nothere"}})
    assert st == 422 and "nothere" in d["error"]["message"]
    st, _ = await call(e, "put", url, {"screensaver": {"style": "page:quiet", "playlist": ["page:quiet", "rain"]}})
    assert st == 200
    assert e.ctx.settings.get_object("display_configs", row.id).doc["screensaver"]["style"] == "page:quiet"
    st, _ = await call(e, "post", f"displays/{row.id}/command", {"command": "screensaver", "screensaver": "page:quiet"})
    assert st == 200 and e.ctx.store.display_state(row.id)["screensaver"] == "page:quiet"
    st, _ = await call(e, "post", f"displays/{row.id}/command", {"command": "screensaver", "screensaver": "page:nothere"})
    assert st == 400

    st, d = await call(e, "post", "screensaver/preview", {"style": "page:quiet", "cols": 80, "rows": 24})
    text = "\n".join("".join(r[0] for r in line) for line in d["lines"])
    assert st == 200 and d["pixel"] is None and "all clear since" in text and "quiet" in text
    assert (await call(e, "post", "screensaver/preview", {"style": "page:nothere"}))[0] == 422

    assert any(u["detail"] == f"screensaver of display {row.id}" for u in page_usage(e.ctx)["quiet"])
    e.ctx.settings.rename_page("quiet", "calm", actor="t")
    sv = e.ctx.settings.get_object("display_configs", row.id).doc["screensaver"]
    assert sv == {"style": "page:calm", "playlist": ["page:calm", "rain"]}

    e.ctx.settings.delete_object("pages", "calm", actor="t")  # the setting stays; other things can still be saved
    st, _ = await call(e, "put", url, {"screensaver": {**sv, "after": 3}})
    assert st == 200


def test_mqtt_takes_the_pages_of_the_configuration():
    from ttywall.config import build_config

    cfg = build_config({"pages": {"quiet": {"boxes": []}}, "displays": {"d1": {}}})
    topic = "ttywall/display/d1/screensaver/set"
    from ttywall.control import mqtt

    ok = mqtt.parse_command(cfg, topic, "page:quiet")
    assert ok is not None and ok.value == "page:quiet"
    assert mqtt.parse_command(cfg, topic, "page:nothere") is None
