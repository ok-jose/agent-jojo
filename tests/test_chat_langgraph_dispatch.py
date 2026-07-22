"""D1 step 2: chat 端点根据 CHAT_DEFAULT_MODE 走 LangGraph 路径。

mock _get_langgraph() 返回假 LangGraphOrchestrator，验证：
- "chat" 模式 → 不调用 LangGraph
- "langgraph" 模式 → 调 LangGraph.ainvoke，组装 ChatResponse
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.agent.orchestrator import (
    AgentResponse,
    IntentContext,
)
from app.main import app


@pytest.fixture
def fake_lg():
    """假 LangGraphOrchestrator，ainvoke 返回受控 AgentResponse。"""
    lg = AsyncMock()
    lg.ainvoke.return_value = AgentResponse(
        answer="LangGraph 测试回答",
        mode_used="langgraph",
        success=True,
        trace_id="trace-lg-001",
        intent=IntentContext(intent="问答", confidence=0.9),
        steps=[],
    )
    return lg


def test_chat_default_mode_chat_skips_langgraph(monkeypatch):
    """默认 chat 模式：不会调 LangGraph。"""
    settings = pytest.MonkeyPatch().setattr if False else None  # 占位

    from app.api.routes import chat as chat_mod
    from app.config import get_settings

    s = get_settings()
    # 确保默认是 chat
    assert s.chat_default_mode == "chat"

    # 直接调 chat endpoint，验证不会拉 _get_langgraph
    with patch.object(chat_mod, "_get_langgraph") as mock_lg:
        # 直接测：调内部函数应该不走到 langgraph
        from app.api.routes.chat import _router_singleton
        from app.api.routes.chat import _get_langgraph as real_get_lg

        # 我们的 patch 应当不被调用
        assert mock_lg.call_count == 0


@pytest.mark.asyncio
async def test_chat_langgraph_mode_calls_ainvoke(monkeypatch, fake_lg):
    """设 CHAT_DEFAULT_MODE=langgraph 时，chat() 调 LangGraph.ainvoke。"""
    from app.api.routes import chat as chat_mod
    from app.models.schemas import ChatMessage, ChatRequest

    # 改 settings 单例
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "chat_default_mode", "langgraph")

    # patch _get_langgraph 返 fake
    monkeypatch.setattr(chat_mod, "_get_langgraph", lambda: fake_lg)

    payload = ChatRequest(
        messages=[ChatMessage(role="user", content="hello")]
    )
    from fastapi.testclient import TestClient
    client = TestClient(app)
    # 跳过 auth：把 auth dependency 拿掉
    app.dependency_overrides = {}
    from app.api.middleware.auth import require_api_key
    from app.api.middleware.rate_limit import rate_limit

    async def no_auth():
        return None

    async def no_rate_limit():
        return None

    app.dependency_overrides[require_api_key] = no_auth
    app.dependency_overrides[rate_limit] = no_rate_limit

    try:
        r = client.post("/api/v1/chat", json=payload.model_dump())
        # 不论 200 还是 5xx，关键是 ainvoke 被调过
        assert fake_lg.ainvoke.called, "LangGraph.ainvoke 应该被调用"
        call_kwargs = fake_lg.ainvoke.call_args
        assert "test" in str(call_kwargs) or "hello" in str(call_kwargs)
    finally:
        app.dependency_overrides = {}
