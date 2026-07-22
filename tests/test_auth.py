"""API key 鉴权中间件单测。

边界：
- api_key_required=False：所有请求都过（开发模式）
- api_key_required=True + api_key="" → 500（配置错误）
- api_key_required=True + 无 header → 401
- api_key_required=True + 错误 key → 401
- api_key_required=True + 正确 key (X-API-Key) → 200
- api_key_required=True + Bearer → 200
- 来源优先级：X-API-Key 优先
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.middleware.auth import require_api_key
from app.config import Settings
import app.api.middleware.auth as auth_mod


def _make_app() -> FastAPI:
    """最小 app：GET /protected 受 require_api_key 保护。"""
    app = FastAPI()

    @app.get("/protected", dependencies=[Depends(require_api_key)])
    async def protected():
        return {"ok": True}

    return app


def _patch(monkeypatch, api_key: str = "", api_key_required: bool = False):
    """monkeypatch app.api.middleware.auth.get_settings —— 因为 require_api_key
    内部是直接调 get_settings()（不是 Depends），fastapi dependency_overrides
    拦不到，只能这样。"""
    monkeypatch.setattr(
        auth_mod, "get_settings",
        lambda: Settings(api_key=api_key, api_key_required=api_key_required),
    )


# ---------------------------------------------------------------------------
# dev 模式（默认）：所有请求都过
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_dev_mode_lets_through_when_required_false(monkeypatch):
    _patch(monkeypatch, api_key="", api_key_required=False)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # 无 header
        assert (await c.get("/protected")).status_code == 200
        # 错 header 也放行
        assert (await c.get("/protected", headers={"X-API-Key": "any"})).status_code == 200
        assert (
            await c.get("/protected", headers={"Authorization": "Bearer evil"})
        ).status_code == 200


# ---------------------------------------------------------------------------
# required=True 边界
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_required_true_with_empty_key_returns_500(monkeypatch):
    """required=True 但 key 空 → 500（不伪装作无鉴权通过）。"""
    _patch(monkeypatch, api_key="", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/protected")
        assert r.status_code == 500
        assert "misconfigured" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_required_true_rejects_missing_header(monkeypatch):
    """required=True + 没 header → 401 含 WWW-Authenticate header。"""
    _patch(monkeypatch, api_key="secret-123", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/protected")
        assert r.status_code == 401
        assert r.headers.get("www-authenticate") == "ApiKey"


@pytest.mark.asyncio
async def test_required_true_accepts_correct_x_api_key(monkeypatch):
    """X-API-Key 对路 → 200。"""
    _patch(monkeypatch, api_key="secret-123", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/protected", headers={"X-API-Key": "secret-123"})
        assert r.status_code == 200
        body = r.json()
        assert body == {"ok": True}


@pytest.mark.asyncio
async def test_required_true_accepts_bearer(monkeypatch):
    """Authorization: Bearer <key> 也认。"""
    _patch(monkeypatch, api_key="bearer-token-xyz", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/protected",
            headers={"Authorization": "Bearer bearer-token-xyz"},
        )
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_required_true_rejects_wrong_x_api_key(monkeypatch):
    """错误 X-API-Key → 401。"""
    _patch(monkeypatch, api_key="correct-key", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/protected", headers={"X-API-Key": "WRONG"})
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_required_true_rejects_wrong_bearer(monkeypatch):
    """错误 Bearer → 401。"""
    _patch(monkeypatch, api_key="correct-key", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=transport) if False else _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/protected",
            headers={"Authorization": "Bearer WRONG"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_x_api_key_takes_precedence_over_bearer(monkeypatch):
    """X-API-Key 写错、Bearer 写对 → 一律 401（X-API-Key 优先读取）。"""
    _patch(monkeypatch, api_key="correct-key", api_key_required=True)
    app = _make_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/protected",
            headers={
                "X-API-Key": "WRONG-HEADER",
                "Authorization": "Bearer correct-key",
            },
        )
        assert r.status_code == 401
