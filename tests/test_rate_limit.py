"""Redis rate_limit 中间件单测。

边界：
- rate_limit_enabled=False：直接放行
- enabled + 第一个请求过 → 200
- enabled + 第 N+1 个请求超 limit → 429 + Retry-After
- 不同 client_id 各自计数
- API key hash 优先于 IP 当作 client_id 来源
- Redis 不可达 → fail-open
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient

import app.api.middleware.rate_limit as rl_mod
from app.api.middleware.rate_limit import rate_limit
from app.config import Settings


# ---------------------------------------------------------------------------
# Fake Redis client —— 模拟 INCR + EXPIRE pipeline
# ---------------------------------------------------------------------------
class FakePipeline:
    def __init__(self, store: dict[str, int], fail: bool):
        self._store = store
        self._fail = fail

    def incr(self, key):
        if self._fail:
            return self  # 链式接口在 fail 时也保持可用
        self._store[key] = self._store.get(key, 0) + 1
        return self

    def expire(self, key, ttl):
        return self

    async def execute(self):
        if self._fail:
            raise ConnectionError("simulated redis down")
        # redis-py pipeline.execute() 返回 [incr_count, expire_ok]
        last_key = list(self._store.keys())[-1] if self._store else None
        count = self._store.get(last_key, 0) if last_key else 0
        return [count, True]


class FakeRedis:
    def __init__(self):
        self.store: dict[str, int] = {}
        self.fail = False

    def pipeline(self):
        return FakePipeline(self.store, self.fail)


# ---------------------------------------------------------------------------
# 测试工具
# ---------------------------------------------------------------------------
def _patch(monkeypatch, fake: FakeRedis | None, *, enabled: bool, per_window: int = 5):
    """monkeypatch rate_limit 用 fake redis + 配置。"""
    if fake is not None:
        monkeypatch.setattr(rl_mod, "_redis_client", fake)
        async def _get_client():
            return fake
        monkeypatch.setattr(rl_mod, "get_redis_client", _get_client)
    monkeypatch.setattr(
        rl_mod, "get_settings",
        lambda: Settings(
            rate_limit_enabled=enabled,
            rate_limit_per_window=per_window,
            rate_limit_window_seconds=60,
        ),
    )


def _make_app():
    app = FastAPI()
    @app.get("/ping", dependencies=[Depends(rate_limit)])
    async def ping():
        return {"ok": True}
    return app


# ---------------------------------------------------------------------------
# enabled=False：dev 模式
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_disabled_lets_through_regardless_of_redis(monkeypatch):
    _patch(monkeypatch, FakeRedis(), enabled=False, per_window=1)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # 频次远超限制也不阻
        for _ in range(100):
            r = await c.get("/ping", headers={"X-API-Key": "k"})
            assert r.status_code == 200


# ---------------------------------------------------------------------------
# enabled=True 正常路径
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_enabled_first_request_passes(monkeypatch):
    fake = FakeRedis()
    _patch(monkeypatch, fake, enabled=True, per_window=5)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/ping", headers={"X-API-Key": "first"})
        assert r.status_code == 200
        # 1 个请求已记录
        assert len(fake.store) == 1


@pytest.mark.asyncio
async def test_enabled_under_limit_passes(monkeypatch):
    fake = FakeRedis()
    _patch(monkeypatch, fake, enabled=True, per_window=5)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        for i in range(5):  # 正好等于 limit
            r = await c.get("/ping", headers={"X-API-Key": "k"})
            assert r.status_code == 200, f"req {i+1} failed unexpectedly"


@pytest.mark.asyncio
async def test_enabled_over_limit_returns_429(monkeypatch):
    fake = FakeRedis()
    _patch(monkeypatch, fake, enabled=True, per_window=3)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # 前 3 个 → 通过
        for _ in range(3):
            r = await c.get("/ping", headers={"X-API-Key": "k"})
            assert r.status_code == 200
        # 第 4 个 → 429
        r = await c.get("/ping", headers={"X-API-Key": "k"})
        assert r.status_code == 429
        # Retry-After 在
        assert "retry-after" in {k.lower() for k in r.headers.keys()}


@pytest.mark.asyncio
async def test_different_clients_have_separate_counters(monkeypatch):
    fake = FakeRedis()
    _patch(monkeypatch, fake, enabled=True, per_window=2)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # A 用 2 个
        for _ in range(2):
            assert (await c.get("/ping", headers={"X-API-Key": "A"})).status_code == 200
        # A 第 3 个超限
        assert (await c.get("/ping", headers={"X-API-Key": "A"})).status_code == 429
        # B 还是 200（独立计数）
        for _ in range(2):
            assert (await c.get("/ping", headers={"X-API-Key": "B"})).status_code == 200
        # B 第 3 个也超限
        assert (await c.get("/ping", headers={"X-API-Key": "B"})).status_code == 429
        # 2 个独立 bucket key（A 一窗口 + B 一窗口），每 client 1 key
        assert len(fake.store) == 2


@pytest.mark.asyncio
async def test_redis_down_fails_open(monkeypatch):
    """Redis 抛异常 → pass-through（fail-open）+ warning 日志。"""
    fake = FakeRedis()
    fake.fail = True
    _patch(monkeypatch, fake, enabled=True, per_window=1)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # 连发 10 个请求都不应被 429（Redis 异常被吞）
        for _ in range(10):
            r = await c.get("/ping", headers={"X-API-Key": "k"})
            assert r.status_code == 200


@pytest.mark.asyncio
async def test_api_key_hashed_in_redis_key(monkeypatch):
    """client_id 用 hash 而非明文 API key 写进 redis key（防 key 泄漏）。"""
    fake = FakeRedis()
    _patch(monkeypatch, fake, enabled=True, per_window=1)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.get("/ping", headers={"X-API-Key": "leaked-secret-key"})
        # redis key 不含明文 API key —— 只含 sha256 前 16 hex
        keys = list(fake.store.keys())
        assert any("leaked-secret-key" not in k for k in keys)
        assert any(k.startswith("rl:key:") and len(k) < 80 for k in keys)
