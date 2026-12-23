"""Live updates of the chat sources (issue #136): the push connection wakes a ``GET``; without it the source polls."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import WSMsgType, web

from tests.plugins.fakes.discord import ALICE, TOKEN as DC_TOKEN, FakeDiscord, message
from tests.plugins.fakes.matrix import OPS, TOKEN as MX_TOKEN, FakeMatrix, event
from tests.plugins.fakes.mattermost import TOKEN as MM_TOKEN, FakeMattermost, post
from tests.plugins.fakes.slack import TOKEN as SL_TOKEN, FakeSlack
from tests.plugins.harness import Harness
from ttywall.plugins.discord import SENT_OPS, DiscordPlugin, _send
from ttywall.plugins.matrix import MatrixPlugin
from ttywall.plugins.mattermost import MattermostPlugin
from ttywall.plugins.slack import SlackPlugin

NOW = 1_800_000_000.0
APP_TOKEN = "xapp-SYNTHETIC-0000"
DC_OPS = "200000000000000001"


class Push:
    """One websocket the test pushes frames into; records what the client sends."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.ws: web.WebSocketResponse | None = None
        self.opened = 0
        self.headers: dict[str, str] = {}

    async def serve(self, request: web.Request, hello: dict | None) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.ws, self.headers = ws, dict(request.headers)
        self.opened += 1
        if hello:
            await ws.send_json(hello)
        async for m in ws:
            if m.type == WSMsgType.TEXT:
                self.sent.append(json.loads(m.data))
                if self.sent[-1].get("op") == 2:
                    await ws.send_json({"op": 0, "t": "READY", "s": 1, "d": {}})
                elif self.sent[-1].get("op") == 1:
                    await ws.send_json({"op": 11})
        return ws


def quick(cls):
    p = cls()
    p.now = lambda: NOW
    p.live_gap, p.live_backoff = 0.01, (0.05, 0.1)
    return p


def details(h):
    return {i.detail for i in h.last.items if i.labels["kind"] == "message"}


async def started(h):
    """An interval of an hour: whatever shows up after the first publish came through the push connection."""
    h.start()
    await h.until(lambda: h.snaps)


class LiveMattermost(FakeMattermost):
    push = None

    async def handle(self, request):
        if request.path == "/api/v4/websocket":
            return await self.push.serve(request, {"event": "hello"})
        return await super().handle(request)


async def test_mattermost_live_reconnects_and_sends_nothing():
    fake = LiveMattermost()
    fake.push = Push()
    await fake.start()
    h = Harness(quick(MattermostPlugin), {"url": fake.url, "channels": ["town"], "live": True}, {"token": MM_TOKEN},
                interval=3600)
    try:
        await started(h)
        await h.until(lambda: fake.push.ws is not None)
        for n, text in enumerate(("first", "second")):
            fake.posts.setdefault("town", []).append(post(f"p{n}", "u1", text, int((NOW - 9 + n) * 1000)))
            await fake.push.ws.send_json({"event": "posted", "broadcast": {"channel_id": "town"}})
            await h.until(lambda: text in details(h))
            await fake.push.ws.close()
            await h.until(lambda: fake.push.opened > n + 1)
        assert fake.push.headers["Authorization"] == f"Bearer {MM_TOKEN}" and fake.push.sent == []
    finally:
        await h.stop()
        await fake.stop()


async def test_without_a_websocket_the_source_still_polls():
    fake = FakeMattermost()  # its websocket path answers like any unknown request
    fake.channels["websocket"] = {}
    await fake.start()
    h = Harness(quick(MattermostPlugin), {"url": fake.url, "channels": ["town"], "live": True}, {"token": MM_TOKEN},
                interval=0.05)
    try:
        await started(h)
        fake.posts["town"] = [post("p1", "u1", "by polling", int((NOW - 5) * 1000))]
        await h.until(lambda: "by polling" in details(h))
    finally:
        await h.stop()
        await fake.stop()


class LiveSlack(FakeSlack):
    push = None

    def allowed(self, method, path):
        return path in ("/api/apps.connections.open", "/socket") or super().allowed(method, path)

    async def handle(self, request):
        if request.path == "/api/apps.connections.open":
            assert request.method == "POST" and request.headers["Authorization"] == f"Bearer {APP_TOKEN}"
            return web.json_response({"ok": True, "url": self.url.replace("http", "ws") + "/socket?ticket=T"})
        if request.path == "/socket":
            return await self.push.serve(request, {"type": "hello"})
        return await super().handle(request)


async def test_slack_socket_mode_only_acknowledges():
    fake = LiveSlack()
    fake.push = Push()
    await fake.start()
    h = Harness(quick(SlackPlugin), {"url": fake.url + "/api", "channels": ["C01", "C02"]},
                {"token": SL_TOKEN, "app_token": APP_TOKEN}, interval=3600)
    try:
        await started(h)
        await h.until(lambda: fake.push.ws is not None)
        await asyncio.sleep(0.2)
        before = len(fake.requests)
        fake.messages["C01"] = [{"ts": f"{NOW - 5:.6f}", "user": "U01", "text": "live now"}]
        await fake.push.ws.send_json({"envelope_id": "e1", "type": "events_api",
                                      "payload": {"event": {"type": "message", "channel": "C01"}}})
        await h.until(lambda: "live now" in details(h))
        history = [p for _, p in fake.requests[before:] if "history" in p]
        assert len(history) == 1 and "channel=C01" in history[0]  # only the changed channel is fetched
        assert fake.push.sent == [{"envelope_id": "e1"}] and fake.violations == []
    finally:
        await h.stop()
        await fake.stop()


def test_slack_live_needs_the_app_token():
    h = Harness(SlackPlugin(), {"channels": ["C01"]}, {"token": SL_TOKEN})
    assert not h.plugin.live_enabled(h.ctx)


class LiveMatrix(FakeMatrix):
    def __init__(self):
        super().__init__()
        self.syncs: list[dict[str, str]] = []
        self.news: asyncio.Queue = asyncio.Queue()

    async def handle(self, request):
        if request.path == "/_matrix/client/v3/sync":
            self.syncs.append(dict(request.query))
            join = {}
            if "since" in request.query:
                join = {await self.news.get(): {"timeline": {"events": [{}]}}}
            return web.json_response({"next_batch": f"s{len(self.syncs)}", "rooms": {"join": join}})
        return await super().handle(request)


async def test_matrix_long_poll():
    fake = LiveMatrix()
    await fake.start()
    h = Harness(quick(MatrixPlugin), {"url": fake.url, "channels": [OPS], "live": True}, {"token": MX_TOKEN},
                interval=3600)
    try:
        await started(h)
        await h.until(lambda: len(fake.syncs) == 2, timeout=10)
        fake.events[OPS] = [event("$1", "@alice:example.com", "synced", int((NOW - 5) * 1000))]
        fake.news.put_nowait(OPS)
        await h.until(lambda: "synced" in details(h))
        assert {s["set_presence"] for s in fake.syncs} == {"offline"} and fake.syncs[1]["since"] == "s1"
        assert json.loads(fake.syncs[0]["filter"])["room"]["rooms"] == [OPS] and fake.violations == []
    finally:
        await h.stop()
        await fake.stop()


class LiveDiscord(FakeDiscord):
    push = None

    def allowed(self, method, path):
        return path in ("/api/v10/gateway", "/gw/") or super().allowed(method, path)

    async def handle(self, request):
        if request.path == "/api/v10/gateway":
            return web.json_response({"url": self.url.replace("http", "ws") + "/gw"})
        if request.path == "/gw/":
            return await self.push.serve(request, {"op": 10, "d": {"heartbeat_interval": 100}})
        return await super().handle(request)


async def test_discord_gateway_identifies_invisible_and_heartbeats():
    fake = LiveDiscord()
    fake.push = Push()
    await fake.start()
    h = Harness(quick(DiscordPlugin), {"url": fake.url + "/api/v10", "channels": [DC_OPS]}, {"token": DC_TOKEN},
                interval=3600)
    try:
        await started(h)
        await h.until(lambda: sum(f["op"] == 1 for f in fake.push.sent) >= 2)
        fake.messages[DC_OPS] = [message("1", ALICE, "over the gateway", NOW - 5)]
        await fake.push.ws.send_json({"op": 0, "t": "MESSAGE_CREATE", "s": 2, "d": {"channel_id": DC_OPS}})
        await h.until(lambda: "over the gateway" in details(h))
        identify = fake.push.sent[0]
        assert identify["op"] == 2 and identify["d"]["intents"] == 1 << 9
        assert identify["d"]["presence"]["status"] == "invisible"
        assert {f["op"] for f in fake.push.sent} <= set(SENT_OPS) and fake.violations == []
    finally:
        await h.stop()
        await fake.stop()


async def test_discord_sends_no_other_operation():
    for op in (0, 3, 4, 6, 8):
        with pytest.raises(RuntimeError):
            await _send(None, op, {})


def test_a_push_address_is_never_downgraded():
    from ttywall.plugins._chat import socket_url

    assert socket_url("wss://gateway.discord.gg", "https://discord.com/api/v10", ".discord.gg")
    for url, base, suffix in (("ws://x.example.com", "https://x.example.com", ""), (None, "http://a", ""),
                              ("wss://evil.example.com", "https://discord.com/api/v10", ".discord.gg"),
                              ("https://x.example.com", "https://x.example.com", "")):
        with pytest.raises(ConnectionError):
            socket_url(url, base, suffix)


async def test_a_restarted_source_does_not_open_connections_in_a_row():
    p = quick(DiscordPlugin)
    p.live_backoff = (60.0, 60.0)
    opened = []

    async def events(ctx):
        opened.append(asyncio.get_running_loop().time())
        raise ConnectionError("gone")
        yield None

    p.live_events = events
    h = Harness(p, {"channels": [DC_OPS]}, {"token": DC_TOKEN})
    for _ in range(3):
        task = asyncio.create_task(p._listen(h.ctx, lambda cid: None))
        await asyncio.sleep(0.12)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(opened) == 1  # Discord limits how often a bot may identify
