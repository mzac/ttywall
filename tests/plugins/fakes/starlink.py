"""A fake Starlink dish gRPC-Web endpoint (synthetic data). Only a get_status POST is allowed."""

from __future__ import annotations

import struct
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from ttywall.plugins import _grpcweb as pb
from ttywall.plugins import starlink as S

PATH = S.PATH


def _f32(field: int, v: float) -> bytes:
    return pb._enc_varint(field << 3 | pb.FIXED32) + struct.pack("<f", v)


def _vi(field: int, v: int) -> bytes:
    return pb._enc_varint(field << 3 | pb.VARINT) + pb._enc_varint(v)


def _ld(field: int, b: bytes) -> bytes:
    return pb._enc_varint(field << 3 | pb.LEN) + pb._enc_varint(len(b)) + b


def status(state: int | None = 1, down_mbps: float = 180.0, up_mbps: float = 22.0, latency: float = 31.0,
           drop: float = 0.002, obstruction: float | None = 0.012, alerts: tuple[int, ...] = (),
           outage: tuple[int, int, float] | None = None, uptime: int = 864000) -> bytes:
    """The ``dish_get_status`` message; ``outage`` = (cause, start_ns, duration_s)."""
    m = _ld(S.ST_DEVICE_INFO, _ld(1, b"dish-synthetic-01") + _ld(S.INFO_HW, b"rev3_proto2") + _ld(S.INFO_SW, b"2026.12.01.mr0"))
    m += _ld(S.ST_DEVICE_STATE, _vi(S.DEV_UPTIME, uptime))
    if state is not None:
        m += _vi(S.ST_STATE, state)
    m += _f32(S.ST_DROP_RATE, drop) + _f32(S.ST_DOWN, down_mbps * 1e6) + _f32(S.ST_UP, up_mbps * 1e6)
    m += _f32(S.ST_LATENCY, latency)
    if obstruction is not None:
        m += _ld(S.ST_OBSTRUCTION, _f32(S.OBS_FRACTION, obstruction)
                                 + _ld(2, struct.pack("<3f", 0.0, 0.1, 0.0)) + _f32(4, 3600.0) + _vi(S.OBS_CURRENT, 0))
    if alerts:
        m += _ld(S.ST_ALERTS, b"".join(_vi(a, 1) for a in alerts))
    if outage:
        m += _ld(S.ST_OUTAGE, _vi(S.OUT_CAUSE, outage[0]) + _vi(S.OUT_START, outage[1])
                 + _vi(S.OUT_DURATION, int(outage[2] * 1e9)))
    return m


class FakeStarlink(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.message = status()
        self.raw: bytes | None = None
        self.status_override: int | None = None
        self.grpc_status = "0"
        self.requests_body: list[bytes] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "POST" and path == PATH

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.requests_body.append(body)
        # a read-only plugin may only ask get_status (field 1004, empty)
        if body != pb.frame(pb.encode_message({S.REQ_GET_STATUS: b""})):
            self.violations.append((request.method, "unexpected request body"))
            return web.Response(status=400)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(body=self.raw, content_type="application/grpc-web+proto")
        out = pb.frame(_ld(RESP, self.message)) + pb.frame(f"grpc-status: {self.grpc_status}\r\n".encode(), 0x80)
        return web.Response(body=out, content_type="application/grpc-web+proto")


RESP = S.RESP_DISH_STATUS
