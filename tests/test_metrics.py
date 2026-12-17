import pytest

from ttywall.control.metrics import Metrics


def test_exposition():
    m = Metrics()
    c = m.counter("ttywall_frames_total", "Frames", ["kind"])
    c.inc(kind="D")
    c.inc(2, kind="D")
    c.inc(kind="H")
    g = m.gauge("ttywall_viewers", "Viewers")
    g.set(3)
    g.dec()
    h = m.histogram("ttywall_render_seconds", "Render", buckets=[0.01, 0.1])
    h.observe(0.005)
    h.observe(0.05)
    h.observe(1)
    out = m.exposition()
    assert 'ttywall_frames_total{kind="D"} 3' in out
    assert "# TYPE ttywall_viewers gauge" in out and "ttywall_viewers 2" in out
    assert 'ttywall_render_seconds_bucket{le="0.01"} 1' in out
    assert 'ttywall_render_seconds_bucket{le="0.1"} 2' in out
    assert 'ttywall_render_seconds_bucket{le="+Inf"} 3' in out
    assert "ttywall_render_seconds_count 3" in out
    assert h.count() == 3 and c.value(kind="D") == 3


def test_errors_and_escaping():
    m = Metrics()
    c = m.counter("x_total", "x", ["a"])
    with pytest.raises(ValueError):
        c.inc(b="1")
    with pytest.raises(ValueError):
        c.inc(-1, a="1")
    with pytest.raises(ValueError):
        m.gauge("x_total")
    assert m.counter("x_total", "x", ["a"]) is c
    c.inc(a='q"\\\n')
    assert 'a="q\\"\\\\\\n"' in m.exposition()
    c.remove(a='q"\\\n')
    assert "q" not in m.exposition().split("TYPE")[1]
