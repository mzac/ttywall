"""Aircraft type / registration database of the adsb source: formats, lookups, download and refresh, enrichment."""

from __future__ import annotations

import gzip
import logging
import os
import random
import resource
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ttywall.plugins import _aircraftdb as A
from ttywall.plugins.adsb import AdsbPlugin as Plugin

TAR = (b"a00001;N1TST;B738;00;BOEING 737-800;2010;Example Air;\n"
       b"a00005;N5TST;C172;00;CESSNA 172;1980;Someone;\n"
       b"a00003;;A20N;00;AIRBUS A-320neo;;;\n"           # unsorted, no registration
       b"zzzzzz;BAD;B738;00;;;;\n"                       # not a hex address
       b"a00009;N9TST;toolong!;00;;;;\n")                # not a type code
OPENSKY = ('"icao24","registration","manufacturername","model","typecode","operator"\n'
           '"a10002","G-TEST","Airbus","A320-232","A320","Example Air"\n'
           '"a10001","G-TST1","Boeing","737-8","B38M",""\n'
           '"a10003","","","","",""\n').encode()


def write(path, data: bytes, gz=False):
    path.write_bytes(gzip.compress(data) if gz else data)
    return str(path)


def test_tar1090_format_plain_and_gzip(tmp_path):
    for gz in (False, True):
        idx = A.load_index(write(tmp_path / "a.csv", TAR, gz))
        assert idx.lookup("a00001") == ("B738", "N1TST")
        assert idx.lookup("A00005") == ("C172", "N5TST")           # case does not matter, unsorted input works
        assert idx.lookup("a00003") == ("A20N", "")
        assert idx.lookup("a00009") == ("", "N9TST")                # an odd type code is dropped, the row stays
        assert idx.lookup("a00002") is None and idx.lookup("nothex") is None and idx.lookup("") is None
        assert len(idx) == 4


def test_opensky_format_is_sorted_on_load(tmp_path):
    idx = A.load_index(write(tmp_path / "o.csv", OPENSKY))
    assert idx.lookup("a10001") == ("B38M", "G-TST1") and idx.lookup("a10002") == ("A320", "G-TEST")
    assert idx.lookup("a10003") is None and len(idx) == 2              # a row with nothing to show takes no slot


def test_unknown_format_or_empty_file_is_refused(tmp_path):
    with pytest.raises(ValueError):
        A.load_index(write(tmp_path / "x", b"hello world\nno columns here\n"))
    with pytest.raises(ValueError):
        A.load_index(write(tmp_path / "y", b""))
    with pytest.raises(ValueError):
        A.load_index(write(tmp_path / "z", b"icao24,foo\n1,2\n"))


class FakeDb:
    def __init__(self):
        self.body, self.etag, self.status, self.requests = gzip.compress(TAR), '"v1"', 200, []

    async def handle(self, request):
        self.requests.append(dict(request.headers))
        if self.status != 200:
            return web.Response(status=self.status)
        if request.headers.get("If-None-Match") == self.etag:
            return web.Response(status=304)
        return web.Response(body=self.body, headers={"ETag": self.etag, "Last-Modified": "Mon, 01 Jan 2029 00:00:00 GMT"})

    async def start(self):
        app = web.Application()
        app.router.add_get("/aircraft.csv.gz", self.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = f"http://127.0.0.1:{self.server.port}/aircraft.csv.gz"

    async def stop(self):
        await self.server.close()


@pytest.fixture
async def fake():
    f = FakeDb()
    await f.start()
    yield f
    await f.stop()


async def test_download_cache_refresh_and_etag(tmp_path, fake):
    clock = [1000.0]
    db = A.AircraftDb(fake.url, str(tmp_path / "cache"), now=lambda: clock[0])
    await db.step()
    assert db.state == "ready" and db.lookup("a00001") == ("B738", "N1TST")
    assert "ttywall/" in fake.requests[0]["User-Agent"] and "If-None-Match" not in fake.requests[0]
    d = tmp_path / "cache" / "aircraftdb"
    assert sorted(p.suffix for p in d.iterdir()) == [".db", ".json"]   # no .part left over
    clock[0] += 3600
    await db.step()
    assert len(fake.requests) == 1                                      # not due for a week
    clock[0] += 8 * 86400
    await db.step()
    assert fake.requests[1]["If-None-Match"] == '"v1"' and fake.requests[1]["If-Modified-Since"]
    assert db.lookup("a00005") == ("C172", "N5TST")                    # 304: the copy stays
    fake.etag, fake.body = '"v2"', gzip.compress(b"a00001;N1NEW;B744;00;;;;\n")
    clock[0] += 8 * 86400
    await db.step()
    assert db.lookup("a00001") == ("B744", "N1NEW") and db.lookup("a00005") is None


async def test_a_damaged_cached_copy_is_dropped_and_downloaded_again(tmp_path, fake):
    clock = [1000.0]
    db = A.AircraftDb(fake.url, str(tmp_path), now=lambda: clock[0])
    await db.step()
    db.file.write_bytes(b"\x1f\x8b garbage")                           # damaged on disk; its etag still matches
    db2 = A.AircraftDb(fake.url, str(tmp_path), now=lambda: clock[0] + 60)
    await db2.step()
    assert db2.state == "ready" and db2.lookup("a00001") == ("B738", "N1TST")
    assert "If-None-Match" not in fake.requests[-1]                      # a full download, not a 304 for a bad file


async def test_restart_uses_the_cached_copy_offline(tmp_path, fake):
    clock = [1000.0]
    db = A.AircraftDb(fake.url, str(tmp_path), now=lambda: clock[0])
    await db.step()
    await fake.stop()
    clock[0] += 100
    db2 = A.AircraftDb(fake.url, str(tmp_path), now=lambda: clock[0])      # a new process, server gone
    await db2.step()
    assert db2.state == "ready" and db2.lookup("a00001") == ("B738", "N1TST")
    fake.server = TestServer(web.Application())                              # so the fixture can close it
    await fake.server.start_server()


async def test_failures_keep_the_old_copy_and_log_once(tmp_path, fake, caplog):
    clock = [1000.0]
    db = A.AircraftDb(fake.url, str(tmp_path), now=lambda: clock[0])
    await db.step()
    caplog.set_level(logging.WARNING, logger="ttywall.plugin.adsb.aircraftdb")
    for status, body in ((500, None), (200, b"not a database at all\n")):
        fake.status = status
        if body:
            fake.body = body
        for _ in range(3):
            clock[0] += 8 * 86400
            await db.step()
            assert db.lookup("a00001") == ("B738", "N1TST") and db.state == "ready"
    assert len([r for r in caplog.records if "aircraft database" in r.message]) == 1
    assert fake.url not in caplog.text
    fake.status, fake.body = 200, gzip.compress(TAR)
    clock[0] += 8 * 86400
    await db.step()
    assert db._fails == 0


async def test_download_over_the_cap_is_refused(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(A, "MAX_DOWNLOAD", 20)
    db = A.AircraftDb(fake.url, str(tmp_path))
    await db.step()
    assert db.index is None and db.state == "failed" and "larger than" in db.error
    assert not list((tmp_path / "aircraftdb").glob("*.part"))


async def test_local_file_is_loaded_and_reloaded_when_it_changes(tmp_path):
    p = tmp_path / "mine.csv"
    write(p, TAR)
    db = A.AircraftDb(str(p), None)
    await db.step()
    assert db.lookup("a00001") == ("B738", "N1TST")
    write(p, b"a00001;N1NEW;B744;00;;;;\n")
    os.utime(p, (time.time() + 5, time.time() + 5))
    await db.step()
    assert db.lookup("a00001") == ("B744", "N1NEW")
    assert A.AircraftDb("file://" + str(p), None).local == str(p)


async def test_no_data_dir_means_no_download(tmp_path, caplog):
    db = A.AircraftDb("http://127.0.0.1:9/x.csv", None)
    await db.step()
    assert db.index is None and db.state == "missing"


def test_cache_is_not_in_a_backup(tmp_path):
    from tests.settings.test_backup import make, members, populate
    st, _key, _tls = populate(tmp_path)
    cache = tmp_path / "cache" / "aircraftdb"
    cache.mkdir(parents=True)
    (cache / "x.db").write_bytes(TAR)
    names = members(make(st, tmp_path))
    assert not [n for n in names if "cache" in n or "aircraftdb" in n]


def _plugin(db, cfg=None):
    p = Plugin(now=lambda: 1_800_000_000.0)
    p._db = db
    return p


def _rec(hex_, typ="", reg=""):
    return {"hex": hex_, "flight": "TST1", "type": typ, "reg": reg, "pos": (1.0, 2.0), "age": 0.0, "ground": False,
            "alt": 30000, "gs": 400.0, "trk": 90.0, "vs": 0.0, "sq": 1200, "emerg": "", "mil": False, "int": False,
            "rssi": None}


def test_facts_fill_type_and_registration_but_keep_what_the_receiver_reports(tmp_path):
    db = A.AircraftDb("/nonexistent", None)
    db.index = A.load_index(write(tmp_path / "a.csv", TAR))
    p = _plugin(db)
    recs = [_rec("a00001"), _rec("a00005", typ="C25A"), _rec("a00077")]
    f = p._facts({}, "aviation", 1_800_000_000.0, recs, None)
    lines = f["names"].split("\n")
    assert lines[0] == "a00001 TST1 B738 N1TST"
    assert lines[1] == "a00005 TST1 C25A N5TST"       # 't' from aircraft.json stays, the registration is filled in
    assert lines[2] == "a00077 TST1 - -"
    p2 = Plugin(now=lambda: 1.0)                       # no database: as before
    assert p2._facts({}, "aviation", 1.0, [_rec("a00001")], None)["names"] == "a00001 TST1 - -"


async def test_plugin_run_starts_and_stops_the_refresh_task(tmp_path, monkeypatch):
    p = tmp_path / "mine.csv"
    write(p, TAR)
    A._dbs.clear()
    from tests.plugins.harness import Harness
    h = Harness(Plugin(), {"input": "sbs", "host": "127.0.0.1", "port": 9, "aircraft_db_url": str(p)})
    t = h.start()
    await h.until(lambda: h.plugin._db is not None and h.plugin._db.index is not None)
    assert h.plugin._db.lookup("a00001") == ("B738", "N1TST")
    await h.stop()
    assert h.plugin._db is None
    A._dbs.clear()


async def test_off_starts_nothing(tmp_path):
    from tests.plugins.harness import Harness
    h = Harness(Plugin(), {"input": "sbs", "host": "127.0.0.1", "port": 9, "aircraft_db": "off"})
    h.start()
    await h.until(lambda: True)
    assert h.plugin._db is None
    await h.stop()


@pytest.mark.skipif(os.environ.get("TTYWALL_SKIP_SLOW"), reason="slow")
def test_500k_rows_memory_and_time(tmp_path):
    rnd = random.Random(1)
    hexes = sorted(rnd.sample(range(0x100000, 0xF00000), 500_000))
    types = [f"{i:04d}" for i in range(2500)]
    p = tmp_path / "big.csv.gz"
    lines = (f"{h:06x};N{h % 99999:05d}X;{types[h % 2500]};00;SOME LONG DESCRIPTION OF A TYPE {h % 2500};19{h % 100:02d};"
             f"OPERATOR NAME {h % 700};\n" for h in hexes)
    with gzip.open(p, "wt") as f:
        f.writelines(lines)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.perf_counter()
    idx = A.load_index(str(p))
    took = time.perf_counter() - t0
    grown_mb = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    assert len(idx) == 500_000 and took < 30
    assert grown_mb < 60, grown_mb
    h = hexes[123456]
    assert idx.lookup(f"{h:06x}") == (types[h % 2500], f"N{h % 99999:05d}X")
    t0 = time.perf_counter()
    for h in hexes[:20000]:
        idx.lookup(f"{h:06x}")
    assert time.perf_counter() - t0 < 1.0
