from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.conftest import FakeClock
from tests.control.helpers import FakeController, FakeRegistry, make_config
from ttywall.control.controller import StoreController
from ttywall.control.http import make_app
from ttywall.control.metrics import Metrics
from ttywall.core.state import Store
from ttywall.plugins.base import load_registry
from ttywall.settings import SettingsStore
from ttywall.settings.process import ProcessSettings
from ttywall.web import passwords
from ttywall.web.auth import AuthService
from ttywall.web.context import WebContext

PRESET = "preset-admin-password"
NEW_PW = "a much better password"


@dataclass
class Env:
    settings: SettingsStore
    store: Store
    auth: AuthService
    ctx: WebContext
    app: Any
    client: TestClient
    clock: FakeClock
    registry: FakeRegistry
    csrf: str = ""
    extra: list = field(default_factory=list)

    @property
    def origin(self) -> str:
        return str(self.client.make_url("/")).rstrip("/")

    def hdr(self, **kw) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf, **kw}

    async def login(self, user: str = "admin", password: str = PRESET, client: TestClient | None = None) -> dict:
        c = client or self.client
        r = await c.post("/api/v1/auth/login", json={"username": user, "password": password})
        assert r.status == 200, await r.text()
        d = await r.json()
        if c is self.client:
            self.csrf = d["csrf_token"]
        return d

    def add_user(self, name: str, role: str, password: str) -> None:
        self.settings.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) VALUES (?,?,?,0,1)",
                                 (name, passwords.hash_password(password), role))

    def add_token(self, scope: str, name: str = "t") -> str:
        tok = "ttwa_1_" + hashlib.sha256(name.encode()).hexdigest()
        self.settings.db.execute("INSERT INTO api_tokens (name, token_hash, scope, created) VALUES (?,?,?,1)",
                                 (name, hashlib.sha256(tok.encode()).hexdigest(), scope))
        return tok


async def build_env(*, data_dir: str | None = None, preset: str | None = PRESET, trusted: tuple[str, ...] = (),
                    settings: SettingsStore | None = None, extra_routes=None, config=None, ha=None) -> Env:
    clock = FakeClock()
    st = settings or SettingsStore.open(ProcessSettings(data_dir=data_dir))
    store = Store(clock=clock)
    store.pages = {}
    reg = FakeRegistry()
    auth = AuthService(st, clock=clock, trusted_proxies=trusted, **({"ha": ha} if ha is not None else {}))
    auth.bootstrap(admin_password=preset)
    plugins = load_registry(())
    st.use_plugin_registry(plugins)
    ctrl = StoreController(store, None)
    cfg = config or make_config()
    ctx = WebContext(settings=st, auth=auth, store=store, controller=ctrl, config_getter=lambda: cfg,
                     registry=reg, plugin_registry=plugins)
    app = make_app(cfg, store, reg, Metrics(), web_ctx=ctx)
    if extra_routes:
        extra_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return Env(st, store, auth, ctx, app, client, clock, reg)


@pytest.fixture
async def env():
    e = await build_env()
    await e.login()
    yield e
    await e.client.close()
    e.settings.close()


@pytest.fixture
async def fresh():
    """A first-run instance: default admin/admin, nothing changed yet."""
    e = await build_env(preset=None)
    yield e
    await e.client.close()
    e.settings.close()
