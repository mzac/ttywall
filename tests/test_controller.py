from ttywall.control.controller import Controller, StoreController, ViewerControl
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store


class FakeViewers:
    def __init__(self):
        self.calls = []

    def command_screen(self, d, on): self.calls.append(("screen", d, on)); return True
    def command_page(self, d, p): self.calls.append(("page", d, p)); return True
    def command_next_page(self, d): self.calls.append(("next", d)); return True
    def command_prev_page(self, d): self.calls.append(("prev", d)); return True
    def command_rotate(self, d, on): self.calls.append(("rotate", d, on)); return True
    def command_identify(self, d): self.calls.append(("identify", d)); return True


def test_controller(clock):
    s = Store(clock=clock)
    v = FakeViewers()
    c = StoreController(s, v)
    assert isinstance(c, Controller) and isinstance(v, ViewerControl)
    c.set_screen("d", False)
    c.set_page("d", "net")
    c.next_page("d")
    c.rotate("d", True)
    c.identify("d")
    assert s.display_state("d") == {"screen": False, "page": "net", "rotate": True}
    assert [x[0] for x in v.calls] == ["screen", "page", "next", "rotate", "identify"]
    s.publish("a", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    c.ack_all()
    assert s.problems()[0].acked
    c.mute(5)
    assert s.is_muted
    c.unmute()
    c.set_flashing(False)
    assert not s.flashing_enabled


def test_controller_without_viewers(clock):
    c = StoreController(Store(clock=clock))
    c.set_page("d", "x")
    c.next_page("d")
