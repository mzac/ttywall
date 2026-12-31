"""The photo page (#905): composing, the scene, the text version, the configuration and that nothing of a photo leaves
memory."""
from __future__ import annotations

import asyncio
import logging
import random

import pytest
import yaml
from PIL import Image

from tests.control.helpers import FakeRegistry
from tests.settings.test_backup import make, members
from tests.photofakes import FakePhotos, photo, picture, source
from ttywall.config import ConfigError, PluginConfig, build_config
from ttywall.control.metrics import Metrics
from ttywall.control.mqtt import MqttBridge
from ttywall.core import photoopts
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.photos import PhotoFrame, PhotoHub, PhotoState
from ttywall.core.state import Snapshot, SourceState, SourceStatus, SourceView, Store
from ttywall.plugins.base import load_registry
from ttywall.render import gfx
from ttywall.core.photos import lost_by_filling
from ttywall.render.gfx.photos import MATS, compose
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import render_page
from ttywall.render.term import XTERM
from ttywall.settings import SettingsStore
from ttywall.settings.process import ProcessSettings

T = 1_800_000_000.0


def card(w=400, h=300):
    return Image.new("RGB", (w, h), (200, 40, 40))


def test_fit_shows_the_whole_photo_and_fill_crops():
    red = (200, 40, 40)
    for background, corner in (("black", (0, 0, 0)), ("mat", MATS["mat"][0]), ("mat-dark", MATS["mat-dark"][0])):
        out = compose(card(1200, 2400), 640, 360, "fit", background)
        assert out.size == (640, 360) and out.getpixel((0, 0)) == corner and out.getpixel((320, 180)) == red
    blur = compose(card(1200, 2400), 640, 360, "fit", "blur")
    assert 40 < blur.getpixel((5, 180))[0] < 130                          # the photo behind itself, darkened
    assert compose(card(1500, 1000), 640, 360, "fill").getpixel((0, 0)) == red          # 16 % is lost: filled
    assert compose(card(1600, 1200), 640, 360, "fill", "black").getpixel((0, 0)) == (0, 0, 0)     # 25 %: whole
    assert compose(card(1500, 1000), 640, 360, "fit", "black").getpixel((0, 0)) == (0, 0, 0)      # fit never cuts
    assert lost_by_filling(400, 300, 640, 360) == pytest.approx(0.25)
    assert compose(card(), 360, 640, "fit", "black").size == (360, 640)
    for strip in (card(1, 1920), card(1920, 1)):                             # odd shapes must not break anything
        for layout in ("auto", "fit", "fill", "pair"):
            assert compose(strip, 640, 360, layout, "blur").size == (640, 360)


def view(state=SourceState.FRESH):
    return SourceView("album1", (), {}, SourceStatus(state=state, last_ok=T - 3600, since=T), T)


def scene(**kw):
    return gfx.make_scene("photos", 640, 360, fmt="xrgb8888", source="album1", background="black", **kw)


def frame(seq=1, new=False, size=(640, 360)):
    return PhotoFrame(card(*size), photo(1, taken=1718000000.0), seq, new)


def test_scene_cuts_to_the_next_frame_and_says_what_is_wrong():
    sc = scene()
    sc.set_data(view())
    st = PhotoState(frame(), 3, 1)
    sc.set_photos(st)
    plain = sc.render(T)
    assert plain.getpixel((320, 180)) == (200, 40, 40) and plain.getpixel((2, 358)) == (200, 40, 40)
    assert sc.render(T + 0.1) is plain and sc.builds == 1
    st.frame = PhotoFrame(Image.new("RGB", (640, 360), (0, 200, 0)), photo(2), 2)
    assert sc.render(T + 0.2).getpixel((320, 180)) == (0, 200, 0)          # at once, not at the next second
    for state, note in ((PhotoState(count=0), "No photos"), (PhotoState(), "Waiting for photos"),
                        (PhotoState(count=2, error="http"), "The photos cannot be shown"), (None, "No such photo source")):
        sc.set_photos(state)
        sc.render(T + 1)
        assert sc._model[1] == note
    sc.set_data(view(SourceState.FAILED))
    sc.set_photos(PhotoState(frame(3), 3, 1))
    pic = sc.render(T + 2)
    assert sc._model[2].startswith("Photos failed since ")
    assert pic.getpixel((320, 180)) == (200, 40, 40)                          # the photo stays


def test_caption_is_off_unless_asked_and_new_is_marked():
    for caption, want in (("none", ""), ("date", "June 2024")):
        sc = scene(caption=caption, tz="UTC")
        sc.set_data(view())
        sc.set_photos(PhotoState(frame(), 3, 1))
        sc.render(T)
        assert sc._model[3] == want
    sc = scene()
    sc.set_data(view())
    sc.set_photos(PhotoState(frame(new=True), 3, 1))
    assert sc.render(T).getpixel((14, 14)) != (200, 40, 40)


def test_upright_screens():
    sc = gfx.make_scene("photos", 360, 640, fmt="rgb565", source="album1", background="black")
    sc.set_data(view())
    sc.set_photos(PhotoState(frame(), 1, 1))
    assert sc.render(T).size == (360, 640)


def test_options():
    o = photoopts.normalise({"scene": "photos", "source": "album1"})
    assert (o["layout"], o["background"], o["order"], o["caption"], o["duration"]) \
        == ("auto", "blur", "shuffle", "none", 30.0)
    for bad in ({"duration": 9}, {"duration": True}, {"order": "random"}, {"layout": "2x2"}, {"caption": "all"},
                {"source": ""}):
        with pytest.raises(ValueError):
            photoopts.normalise({"source": "album1", **bad})


def test_config_checks_the_page():
    def build(g):
        return build_config({"pages": {"p": {"graphics": g}}})

    build({"scene": "photos", "source": "album1", "layout": "fill", "duration": 10, "order": "newest", "caption": "date"})
    for bad in ({"scene": "photos"}, {"scene": "photos", "source": "a", "duration": 5},
                {"scene": "photos", "source": "a", "layout": "2x2"},
                {"scene": "photos", "source": "a", "night_from": "22:00"},
                {"scene": "cameras", "cameras": ["a/b"], "layout": "frame"},
                {"scene": "cameras", "cameras": ["a/b"], "layout": "fill"}):
        with pytest.raises(ConfigError):
            build(bad)


PAGE = {"boxes": [], "graphics": {"scene": "photos", "source": "album1", "order": "chronological", "caption": "date"}}
KEY = ("album1", "chronological", 30.0)


def page_text(grid):
    return "\n".join("".join(chr(c) for c in grid.cp[y * grid.cols:(y + 1) * grid.cols]) for y in range(grid.rows))


def header():
    return HeaderInfo(display_id="d1", page_name="family", page_index=0, page_count=1, now=T, timezone="UTC")


@pytest.mark.asyncio
async def test_text_version_shows_a_position_and_never_fetches():
    plugin = FakePhotos(range(348))
    hub = PhotoHub(lambda sid: source(plugin), autorun=False, rnd=random.Random(1))
    store = Store()
    store.register_source("album1", 300.0)
    store.pages = {"family": PAGE}
    store.photos = hub

    def text(cols, rows):
        return page_text(render_page(store, "family", cols, rows, XTERM, 0, header()))

    assert "[photos] 348" in text(100, 30) and plugin.fetched == []
    hub.want(*KEY)
    await hub.tick(KEY)
    for cols, rows in ((40, 8), (160, 45), (240, 67)):
        out = text(cols, rows)
        assert "[photos] 1 of 348" in out and "7f3a" not in out and "2023" not in out


class Album(FakePhotos):
    def __init__(self):
        super().__init__(range(0))
        self.listing = [photo(n, place="MARKERPLACE", people=("MARKERNAME",)) for n in range(4)]
        self.data = {self.listing[0].id: picture(1)}
        self.broken = {self.listing[1].id: RuntimeError("MARKERURL " + self.listing[1].id)}

    async def poll(self, ctx):
        return Snapshot(items=(), facts={"photos": len(self.listing)})


@pytest.mark.asyncio
async def test_nothing_of_a_photo_leaves_memory(tmp_path, caplog):
    """A running source, a slideshow and a failing picture; then the mirror text, the state, the saved state, metrics,
    MQTT, the logs, the YAML export and a backup hold no id, no caption part and no picture."""
    caplog.set_level(logging.DEBUG)
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    st.put_object("plugins", "album1", {"id": "album1", "type": "fakephotos"}, actor="t")
    store = Store(runtime=st)
    store.pages = {"family": PAGE}
    registry = load_registry()
    registry.register(Album)
    metrics = Metrics()
    sched = Scheduler(store, registry, RuleSet([]), metrics)
    hub = PhotoHub(sched.photo_source, autorun=False)
    store.photos = hub
    sched.start([PluginConfig("album1", "fakephotos", {"id": "album1", "type": "fakephotos"})])
    try:
        for _ in range(200):
            await asyncio.sleep(0.01)
            if sched.photo_source("album1") is not None and store.view("album1").facts:
                break
        for _ in range(3):
            hub.want(*KEY)
            await hub.tick(KEY)
        assert hub.peek(*KEY).frame is not None
        mirror = page_text(render_page(store, "family", 100, 30, XTERM, 0, header()))
        assert "[photos] 1 of 4" in mirror
        sent = []

        class Client:
            async def publish(self, topic, payload, qos=0, retain=False):
                sent.append((topic, payload))

        cfg = build_config({"plugins": [{"id": "album1", "type": "adsb", "url": "http://192.0.2.10/x"}],
                            "pages": {"family": PAGE}, "displays": {"d1": {"pages": ["family"]}}})
        bridge = MqttBridge(cfg, store, FakeRegistry(), None)
        await bridge._publish_discovery(Client())
        await bridge._publish_state(Client(), force=True)
        assert sent
        store.save()
        archive = make(st, tmp_path)
        everything = "\n".join([mirror, repr(store.view("album1")), repr(st.runtime_read()), metrics.exposition(),
                                repr(sent), caplog.text, yaml.safe_dump(st.export()),
                                *(v.decode("latin-1") for v in members(archive).values())])
        for needle in ("7f3a", "MARKERPLACE", "MARKERNAME", "MARKERURL", "JFIF", "2023-11"):
            assert needle not in everything, needle
    finally:
        await hub.close()
        await sched.stop()
        st.close()
