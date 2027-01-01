"""The AIVDM decoder: the example sentences published in https://gpsd.gitlab.io/gpsd/AIVDM.html (and gpsd's test
data), the limits on untrusted input, and fuzzing."""

from __future__ import annotations

import random

import pytest

from tests.plugins.fakes import ais_nmea as F
from ttywall.plugins import _aivdm as A

T1 = "!AIVDM,1,1,,A,14eG;o@034o8sd<L9i:a;WF>062D,0*7D"
T4 = "!AIVDM,1,1,,A,403OviQuMGCqWrRO9>E6fE700@GO,0*4D"
T5 = ["!AIVDM,2,1,1,A,55?MbV02;H;s<HtKR20EHE:0@T4@Dn2222222216L961O5Gf0NSQEp6ClRp8,0*1C",
      "!AIVDM,2,2,1,A,88888888880,2*25"]
T14 = "!AIVDM,1,1,,A,>5?Per18=HB1U:1@E=B0m<L,2*51"
T18 = "!AIVDM,1,1,,A,B52K>;h00Fc>jpUlNV@ikwpUoP06,0*4C"
T19 = "!AIVDM,1,1,,B,C5N3SRgPEnJGEBT>NhWAwwo862PaLELTBJ:V00000000S0D:R220,0*0B"
T21 = ["!AIVDM,2,1,5,B,E1mg=5J1T4W0h97aRh6ba84<h2d;W:Te=eLvH50```q,0*46", "!AIVDM,2,2,5,B,:D44QDlp0C1DU00,2*36"]
T24A = "!AIVDM,1,1,,A,H42O55i18tMET00000000000000,2*6D"
T24B = "!AIVDM,1,1,,A,H42O55lti4hhhilD3nink000?050,0*40"
T27 = "!AIVDM,1,1,,B,KC5E2b@U19PFdLbMuc5=ROv62<7m,0*16"


def decode(*lines: str):
    d, msg = A.Decoder(), None
    for line in lines:
        msg = d.line(line, 0.0) or msg
    return msg


def test_class_a_position():
    m = decode(T1)
    assert (m.type, m.mmsi, m.own) == (1, 316001245, False)
    d = m.data
    assert (d["status"], d["speed_kn"], d["course_deg"], d["heading_deg"]) == (0, 19.6, 235.0, 235)
    assert d["lat"] == pytest.approx(49.200283) and d["lon"] == pytest.approx(-123.87775)


def test_base_station():
    m = decode(T4)
    assert (m.type, m.mmsi) == (4, 3669702)
    assert m.data["lat"] == pytest.approx(36.883767) and m.data["lon"] == pytest.approx(-76.352362)


def test_static_data_in_two_parts():
    m = decode(*T5)
    assert (m.type, m.mmsi) == (5, 351759000)
    assert m.data == {"imo": 9134270, "callsign": "3FOF8", "name": "EVER DIADEM", "ship_type": 70,
                      "destination": "NEW YORK", "to_bow_m": 225, "to_stern_m": 70, "to_port_m": 1,
                      "to_starboard_m": 31, "eta": {"month": 5, "day": 15, "hour": 14, "minute": 0},
                      "draught_m": 12.2}


def test_safety_broadcast():
    m = decode(T14)
    assert (m.type, m.mmsi, m.data) == (14, 351809000, {"text": "RCVD YR TEST MSG"})


def test_class_b_positions():
    m = decode(T18)
    assert (m.mmsi, m.data["speed_kn"], m.data["course_deg"]) == (338087471, 0.1, 79.6)
    assert "heading_deg" not in m.data  # 511
    assert m.data["lat"] == pytest.approx(40.68454) and m.data["lon"] == pytest.approx(-74.072132)
    m = decode(T19)
    assert (m.mmsi, m.data["name"], m.data["ship_type"]) == (367059850, "CAPT.J.RIMES", 70)
    assert (m.data["speed_kn"], m.data["to_bow_m"], m.data["to_stern_m"]) == (8.7, 5, 21)


def test_aid_to_navigation_with_name_extension():
    m = decode(*T21)
    assert (m.type, m.mmsi, m.data["name"]) == (21, 123456789, "CHINA ROSE MURPHY EXPRESS ALERT")
    assert m.data["virtual"] is False and m.data["lat"] == pytest.approx(47.920618)


def test_class_b_static_parts():
    a, b = decode(T24A), decode(T24B)
    assert a.mmsi == b.mmsi == 271041815
    assert a.data == {"part": "A", "name": "PROGUY"}
    assert b.data == {"part": "B", "ship_type": 60, "callsign": "TC6163", "to_bow_m": 0, "to_stern_m": 15,
                      "to_port_m": 0, "to_starboard_m": 5}


def test_auxiliary_craft_has_a_mothership_not_dimensions():
    d = decode(*F.type_b(981990001, 37)).data
    assert d == {"part": "B", "ship_type": 37}


def test_long_range():
    m = decode(T27)
    assert (m.type, m.mmsi, m.data["status"], m.data["speed_kn"], m.data["course_deg"]) == (27, 206914217, 2, 57, 167)
    assert m.data["lat"] == pytest.approx(4.84) and m.data["lon"] == pytest.approx(137.023333)


def test_not_available_values_are_left_out():
    m = decode(*F.class_a(199000001, None, None, speed=None))
    assert m.data == {"status": 0}


def test_talkers_tag_blocks_and_own_ship():
    for talker in ("BSVDM", "ABVDM", "ANVDM"):
        assert decode(*F.class_a(199000001, 1, 1, talker=talker)).mmsi == 199000001
    own = decode(*F.class_a(199000001, 1, 1, talker="AIVDO"))
    assert own.own
    line = F.class_a(199000001, 1, 1)[0]
    assert decode("\\s:TEST,c:1800000000*00\\" + line).mmsi == 199000001
    assert decode("\\g:1-2-1234*00\\\\s:TEST*00\\" + line).mmsi == 199000001
    assert decode("\\s:never closed " + line) is None


def test_wrong_checksum_and_layouts_are_counted_and_dropped():
    d = A.Decoder()
    good = F.class_a(199000001, 1, 1)[0]
    long = F.sentence("AIVDM,1,1,,A," + "0" * 600 + ",0")
    for bad in (good[:-2] + ("00" if good[-2:] != "00" else "01"), good[:-3], good[1:], "$GPGGA,1,2,3*00", long,
                F.sentence("AIVDM,1,1,,A,ab~cd,0"), F.sentence("AIVDM,1,1,,A,XXXX,0"),
                F.sentence("AIVDM,1,1,,A,0000,6"), F.sentence("AIVDM,10,1,,A,0000,0"),
                F.sentence("AIVDM,1,2,,A,0000,0"), F.sentence("AIVDM,1,1,,AB,0000,0"),
                F.sentence("AIVDM,1,1,,A,,0"), F.sentence("AIVDM,1,1,A,0000,0,1,2")):
        assert d.line(bad, 0.0) is None, bad
    assert d.bad == 13 and d.messages == 0
    assert d.line(good, 0.0) is not None


def test_fill_bits_and_short_messages():
    d = A.Decoder()
    assert d.line(F.sentence("AIVDM,1,1,,A,14eG;o@034,0"), 0.0) is None  # too short for its type
    assert d.ignored == {1: 1}
    assert A.Bits("w", 0).u(0, 6) == 63 and A.Bits("w", 2).n == 4 and A.Bits("w", 2).u(0, 6) == 60
    assert A.Bits("0", 5).u(0, 8) == 0
    # 420 bits (no DTE, no spare) is still a type 5
    p = F.Payload(5, 199000001).u(0, 2).u(0, 30).t("TST1", 7).t("TEST", 20).u(70, 8)
    p.u(0, 30).u(0, 4).u(0, 20).u(0, 8).t("", 20)
    assert len(p.bits) == 422
    assert decode(*F.sentences(p)).data == {"callsign": "TST1", "name": "TEST", "ship_type": 70}


def test_unknown_types_are_counted_by_type():
    d = A.Decoder()
    for _ in range(3):
        assert d.line(F.sentences(F.Payload(8, 199000001).u(0, 130))[0], 0.0) is None
    assert d.ignored == {8: 3} and d.bad == 0 and d.sentences == 3
    assert d.line(F.class_a(0, 1, 1)[0], 0.0) is None and d.bad == 1  # MMSI 0


def test_parts_lost_late_or_out_of_order():
    first, second = F.static(199000001, "TEST CARGO 1")
    d = A.Decoder()
    assert d.line(second, 0.0) is None and d.incomplete == 1  # part 1 was lost
    assert d.line(first, 1.0) is None and d.line(second, 1.5).type == 5
    d.line(first, 10.0)
    assert d.line(second, 15.1) is None  # older than 5 s
    assert d.incomplete == 3
    d.line(first, 20.0)
    d.line(first, 20.1)  # again: the earlier one is gone
    assert d.line(second, 20.2).type == 5 and d.line(second, 20.3) is None
    three = F.sentences(F.Payload(5, 199000001).u(0, 400), size=30)
    assert len(three) == 3
    assert [d.line(x, 30.0) for x in (three[0], three[2], three[1])] == [None, None, None]
    assert not d._open


def test_parts_are_kept_apart_by_channel_sequence_and_sender():
    a = F.static(199000001, "TEST A", seq=1, channel="A")
    b = F.static(199000002, "TEST B", seq=1, channel="B")
    d = A.Decoder()
    assert d.line(a[0], 0.0) is None and d.line(b[0], 0.0) is None
    assert d.line(a[1], 0.0).mmsi == 199000001 and d.line(b[1], 0.0).mmsi == 199000002
    assert d.line(a[0], 0.0, "x") is None and d.line(a[1], 0.0, "y") is None
    assert d.line(a[1], 0.0, "x").mmsi == 199000001


def test_open_assemblies_and_payload_are_bounded():
    d = A.Decoder()
    for i in range(500):
        d.line(F.sentence(f"AIVDM,2,1,{i % 10},A,0000,0"), 0.0, i)
    assert len(d._open) == A.MAX_OPEN and d.incomplete == 500 - A.MAX_OPEN
    d = A.Decoder()
    for i in range(1, 10):
        assert d.line(F.sentence(f"AIVDM,9,{i},1,A,{'0' * 60},0"), 0.0) is None
    assert d.bad == 1 and not d._open


def lines_into(d: A.Decoder):
    got = []

    def bad():
        d.bad += 1

    return A.Lines(lambda text: got.append(d.line(text, 0.0)), bad), got


def test_lines_split_anywhere():
    d = A.Decoder()
    lines, got = lines_into(d)
    data = ("\r\n".join(F.fleet()) + "\r\n").encode()
    for i in range(0, len(data), 7):
        lines.feed(data[i:i + 7])
    assert d.sentences == len(F.fleet()) and d.bad == 0


def test_five_megabytes_of_garbage():
    d = A.Decoder()
    lines, _ = lines_into(d)
    rng = random.Random(7)
    for _ in range(80):
        lines.feed(rng.randbytes(65536))
        assert len(lines._buf) <= A.MAX_LINE
    lines.feed(b"x" * 1_000_000)  # one endless line
    assert lines._buf == b"" and len(d._open) <= A.MAX_OPEN and d.messages == 0 and d.bad > 0
    lines.feed(b"\n" + F.class_a(199000001, 1, 1)[0].encode() + b"\n")
    assert d.messages == 1


def test_fuzz_sentences_with_right_checksums():
    """Random and mutated payloads that pass the checksum: nothing raises, nothing grows."""
    rng = random.Random(11)
    alphabet = "".join(chr(c) for c in range(32, 127))
    armoring = "".join(chr(c) for c in (*range(48, 88), *range(96, 120)))
    d = A.Decoder()
    for i in range(20000):
        if i % 2:
            kind = rng.choice([*A.TYPES, 0, 6, 8, 63])
            payload = F.armor(format(kind, "06b"))[0] + "".join(rng.choices(armoring, k=rng.randint(0, 90)))
            total = rng.choice((1, 1, 1, 2, 9))
            body = f"AIVDM,{total},{rng.randint(1, total)},{rng.randint(0, 9)},{rng.choice('AB')},{payload},{rng.randint(0, 5)}"
        else:
            body = "AIVDM," + "".join(rng.choices(alphabet, k=rng.randint(0, 100)))
        d.line(F.sentence(body), i / 1000, rng.randint(0, 3))
    assert d.messages > 1000 and len(d._open) <= A.MAX_OPEN
    for line in (T1, T14, T18, T19, T27, T24B):
        for _ in range(500):
            chars = list(line[1:-3])
            chars[rng.randrange(5, len(chars))] = rng.choice(alphabet)
            d.line(F.sentence("".join(chars)), 100.0)
