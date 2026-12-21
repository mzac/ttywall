"""A node that left an EMQX cluster stops counting (#540)."""
from __future__ import annotations

from ttywall.plugins import self_health as S


def test_gone_node_dropped():
    st = S._Watch()
    st.msgs = {"$SYS/brokers/a@x/stats/connections/count": b"3", "$SYS/brokers/b@x/stats/connections/count": b"5"}
    st.hist = {"$SYS/brokers/b@x/metrics/messages/received": [(0.0, 1.0), (9.0, 2.0)]}
    st.node_rx = {"a@x": 1000.0, "b@x": 100.0}
    S._drop_gone_nodes(st, 1000.0)
    assert S.read_sys(st.msgs)["clients"] == 3
    assert "b@x" not in st.node_rx and not st.hist


def test_single_node_kept():
    st = S._Watch()
    st.msgs = {"$SYS/brokers/a@x/stats/connections/count": b"3"}
    st.node_rx = {"a@x": 1.0}
    S._drop_gone_nodes(st, 5000.0)
    assert st.msgs


def test_node_of():
    assert S._node_of("$SYS/brokers/a@x/uptime") == "a@x"
    assert S._node_of("$SYS/broker/uptime") == ""


def test_reconnect_clears_samples_keeps_values_and_restarts_node_clocks():
    st = S._Watch()
    st.msgs = {"$SYS/brokers/a@x/stats/connections/count": b"3", "$SYS/brokers/b@x/stats/connections/count": b"5"}
    st.hist = {"$SYS/brokers/a@x/metrics/messages/received": [(0.0, 1.0), (9.0, 2.0)]}
    st.node_rx = {"a@x": 10.0, "b@x": 20.0}
    S._on_reconnect(st, 1000.0)
    assert not st.hist and S.read_sys(st.msgs)["clients"] == 8    # values stay shown until new ones arrive
    assert st.node_rx == {"a@x": 1000.0, "b@x": 1000.0}
    st.node_rx["a@x"] = 1400.0                                    # only a publishes after the reconnect
    S._drop_gone_nodes(st, 1400.0)
    assert set(st.node_rx) == {"a@x"} and S.read_sys(st.msgs)["clients"] == 3
