"""业务 Agent 路由单测：3 个 endpoint + 异常路径。

测试策略：
- 不打真实 LLM：用 base_agent.MockModelRouter 注入
- 不构造真实 ModelRouter：monkeypatch _get_router 返回 MockModelRouter
- 用 httpx.AsyncClient + ASGITransport 测 FastAPI（modern async 测试风格）
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.agents._base.base_agent import MockModelRouter
from app.api.routes import agents as agents_route
from app.main import app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_agent_singletons(monkeypatch):
    """每个 case 前清空单例 + 注入 mock router，确保测试隔离。

    关键点：要 monkeypatch `agents._get_router`（agents 模块本地绑定），
    而不是 `chat_route._get_router`（chat 模块属性）。Python import 时把名字
    绑到 agents 的本地命名空间，修改原模块属性不会影响已 import 的引用。
    """
    agents_route._agent_singletons.clear()

    mock_router = MockModelRouter(
        scripted=[
            # 第一次 LLM 调用：直接给 Final Answer（最快路径）
            "Thought: 直接答复。\nFinal Answer: 这是一条 mock 回复。",
        ]
    )
    monkeypatch.setattr(agents_route, "_get_router", lambda: mock_router)
    yield
    agents_route._agent_singletons.clear()


@pytest.fixture
async def client():
    """异步 HTTP 客户端（绑定到 FastAPI app）。"""
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---------------------------------------------------------------------------
# GET /agents
# ---------------------------------------------------------------------------
async def test_list_agents_returns_registry(client: httpx.AsyncClient) -> None:
    """列出所有注册的业务 Agent（当前应有 hr + cs 两个）。"""
    resp = await client.get("/api/v1/agents")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    names = {item["name"] for item in data["agents"]}
    assert names == {"hr", "cs"}
    for item in data["agents"]:
        assert "display_name" in item
        assert "description" in item
        assert isinstance(item["tools"], list)


async def test_list_agents_tools_non_empty_after_init(client: httpx.AsyncClient) -> None:
    """列表时每个 agent 都被初始化过，工具列表非空。"""
    resp = await client.get("/api/v1/agents")
    data = resp.json()
    by_name = {item["name"]: item for item in data["agents"]}
    assert len(by_name["hr"]["tools"]) >= 1
    assert len(by_name["cs"]["tools"]) >= 1
    # system_prompt_preview 应有内容（200 字以内）
    assert by_name["hr"]["system_prompt_preview"]


# ---------------------------------------------------------------------------
# GET /agents/{name}
# ---------------------------------------------------------------------------
async def test_get_single_agent_hr(client: httpx.AsyncClient) -> None:
    """获取 HR agent 元信息。"""
    resp = await client.get("/api/v1/agents/hr")
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "hr"
    assert "招聘" in data["display_name"]
    assert isinstance(data["tools"], list)
    assert len(data["tools"]) >= 1
    assert len(data["system_prompt_preview"]) > 0


async def test_get_unknown_agent_returns_404(client: httpx.AsyncClient) -> None:
    """未注册的 Agent 名返回 404。"""
    resp = await client.get("/api/v1/agents/unknown_agent")
    assert resp.status_code == 404
    assert "未注册" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# POST /agents/{name}/invoke
# ---------------------------------------------------------------------------
async def test_invoke_hr_returns_answer_and_evaluation(client: httpx.AsyncClient) -> None:
    """成功调用 HR agent：返回 answer + 评估报告 + trace_id + 步骤。"""
    resp = await client.post(
        "/api/v1/agents/hr/invoke",
        json={"query": "帮我找一个 Python 后端工程师"},
    )
    assert resp.status_code == 200
    data = resp.json()
    # 基础字段
    assert data["answer"]
    # 关键断言：mock 真的生效了（不是真打了真实 LLM）
    assert data["answer"] == "这是一条 mock 回复。"
    assert data["intent"]
    assert "trace_id" in data
    # 评估字段（mock 直接给 Final Answer，score 应 > 0）
    assert data["evaluation"] is not None
    assert 0 <= data["evaluation"]["score"] <= 100
    assert isinstance(data["evaluation"]["passed"], bool)
    # 步骤字段（ReAct 跑了一步就 Final Answer）
    assert isinstance(data["steps"], list)
    assert len(data["steps"]) >= 1


async def test_invoke_with_session_id(client: httpx.AsyncClient) -> None:
    """可选 session_id 字段能正常传递（不报错）。"""
    resp = await client.post(
        "/api/v1/agents/cs/invoke",
        json={"query": "查一下订单", "session_id": "test-session-001"},
    )
    assert resp.status_code == 200
    assert resp.json()["answer"]


async def test_invoke_unknown_agent_returns_404(client: httpx.AsyncClient) -> None:
    """调用未注册的 Agent 返回 404。"""
    resp = await client.post(
        "/api/v1/agents/unknown_agent/invoke",
        json={"query": "test"},
    )
    assert resp.status_code == 404


async def test_invoke_empty_query_returns_422(client: httpx.AsyncClient) -> None:
    """空 query 触发 Pydantic min_length=1 校验，返回 422。"""
    resp = await client.post(
        "/api/v1/agents/hr/invoke",
        json={"query": ""},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 异常路径：_get_router 不可用时 list_agents 优雅降级
# ---------------------------------------------------------------------------
async def test_list_agents_graceful_when_router_unavailable(monkeypatch) -> None:
    """当 _get_router raise HTTPException（无 API key）时，list_agents 不抛 503，
    而是返回 prompt_preview 提示未初始化。"""
    from fastapi import HTTPException

    def _raise_503() -> Any:
        raise HTTPException(status_code=503, detail="mock 503")

    monkeypatch.setattr(agents_route, "_get_router", _raise_503)
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get("/api/v1/agents")
    assert resp.status_code == 200
    data = resp.json()
    for item in data["agents"]:
        assert "未初始化" in item["system_prompt_preview"]
        assert item["tools"] == []
