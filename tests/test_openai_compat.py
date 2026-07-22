"""OpenAI /v1/chat/completions 兼容端点单测。

覆盖：
- 转换函数：OpenAI request → ChatRequest → OpenAI response 三段
- 端点拒绝流式请求
- 端点拒绝 n>1
- 端点拒绝空 messages
- 端点接受基本对话请求，返回合法 OpenAI shape
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes.openai_compat import (
    OpenAIChatRequest,
    _internal_to_openai,
    _openai_to_internal,
)
from app.api.routes.openai_compat import router as openai_router


# ---------------------------------------------------------------------------
# 纯函数测试
# ---------------------------------------------------------------------------
def test_openai_to_internal_keeps_messages():
    """messages 全量透传 + use_rag=None 触发意图自动门。"""
    oai = OpenAIChatRequest(
        model="gpt-4",
        messages=[
            {"role": "system", "content": "You are helpful"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ],
        temperature=0.3,
        max_tokens=512,
    )
    chat_req = _openai_to_internal(oai)
    assert len(chat_req.messages) == 3
    assert chat_req.messages[0].role == "system"
    assert chat_req.model == "gpt-4"
    assert chat_req.temperature == 0.3
    assert chat_req.max_tokens == 512
    assert chat_req.use_rag is None  # None = 意图自动门


def test_openai_to_internal_filters_none_content():
    """OpenAI assistant tool_calls-only 消息（content=None）应被过滤。"""
    oai = OpenAIChatRequest(
        model="gpt-4",
        messages=[
            {"role": "user", "content": "what's the weather?"},
            {"role": "assistant", "content": None},  # tool_calls-only msg
            {"role": "user", "content": "thanks!"},
        ],
    )
    chat_req = _openai_to_internal(oai)
    # None content 应被排除（避免 Pydantic ChatMessage 校验失败）
    assert len(chat_req.messages) == 2
    assert all(m.content for m in chat_req.messages)


def test_openai_to_internal_temperature_default():
    """temperature 缺省 → 默认 0.7（与现有 ChatRequest 行为一致）。"""
    oai = OpenAIChatRequest(model="m", messages=[{"role": "user", "content": "x"}])
    assert _openai_to_internal(oai).temperature == 0.7


def test_internal_to_openai_wraps_standard_fields():
    """ChatResponse JSON 包装为合法 OpenAI shape。

    验证：choices[0].message 必有 role/content、finish_reason=stop、usage 必填字段齐全。
    """
    chat_resp_json = {
        "id": "abc-123",
        "model": "qwen-plus",
        "content": "hello",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    oai = _internal_to_openai(chat_resp_json, requested_model="gpt-4")
    assert oai["id"] == "abc-123"
    assert oai["object"] == "chat.completion"
    assert oai["model"] == "qwen-plus"  # 实际使用的覆盖 requested
    assert "choices" in oai and len(oai["choices"]) == 1
    msg = oai["choices"][0]["message"]
    assert msg["role"] == "assistant"
    assert msg["content"] == "hello"
    assert oai["choices"][0]["finish_reason"] == "stop"
    assert oai["usage"]["total_tokens"] == 15


def test_internal_to_openai_includes_vendor_extension():
    """agent_jojo 厂商扩展携带 citations / trace_id / rag_used。"""
    chat_resp_json = {
        "id": "x",
        "content": "ans [1]",
        "rag_used": True,
        "trace_id": "trace-xyz",
        "citations": [{"index": 1, "result_id": "c1", "snippet": "..."}],
        "retrieved_chunks": [{"id": "c1", "content": "x", "score": 0.9}],
    }
    oai = _internal_to_openai(chat_resp_json, requested_model="m")
    ext = oai["agent_jojo"]
    assert ext["trace_id"] == "trace-xyz"
    assert ext["rag_used"] is True
    assert len(ext["citations"]) == 1
    assert len(ext["retrieved_chunks"]) == 1


def test_internal_to_openai_usage_fallback_when_missing():
    """usage 字段缺失或 None 时回默认 0。"""
    out = _internal_to_openai(
        {"id": "x", "model": "m", "content": "ok", "usage": None},
        requested_model="m",
    )
    assert out["usage"]["prompt_tokens"] == 0
    assert out["usage"]["completion_tokens"] == 0
    assert out["usage"]["total_tokens"] == 0


# ---------------------------------------------------------------------------
# 端点拒绝路径（用最小 FastAPI app，子路由直接挂上，无 lifespan）
# ---------------------------------------------------------------------------
def _make_min_app() -> FastAPI:
    """测试用 FastAPI 实例，仅挂 openai_compat router。

    跳过完整 app 的 lifespan（避免起 PG / Milvus 等重依赖）。
    Pydantic schema 校验发生在路由之前，对 lifespan 依赖最小。
    """
    app = FastAPI()
    app.include_router(openai_router)
    return app


@pytest.mark.asyncio
async def test_endpoint_rejects_stream():
    """stream=true 应返回 400。"""
    app = _make_min_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
        )
    assert r.status_code == 400
    assert "stream" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_endpoint_rejects_n_greater_than_one():
    """n>1 应返回 400（不是 silently fallback 到 1）。"""
    app = _make_min_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4",
                "messages": [{"role": "user", "content": "hi"}],
                "n": 3,
            },
        )
    assert r.status_code == 400
    assert "n>1" in r.json()["detail"] or "n=3" in r.json()["detail"]


@pytest.mark.asyncio
async def test_endpoint_rejects_empty_messages():
    """messages=[] 应返回 400。"""
    app = _make_min_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/v1/chat/completions",
            json={"model": "gpt-4", "messages": []},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_endpoint_rejects_missing_messages_key():
    """messages 字段缺失（顶层 schema 校验）。"""
    app = _make_min_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/v1/chat/completions", json={"model": "gpt-4"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_endpoint_accepts_minimal_valid_request_parsing_only():
    """最小合法请求：仅 model + 1 条 user message，schema 校验通过。

    这里不发起对 /chat 的 hop（避免起 /chat 链路依赖），只验端点接受 schema
    后再 chat_req 转换是否成功。完整 E2E 留给真实环境集成。
    """
    # 装一个 stub /chat 路由；最小 app 无 lifespan，无 api_prefix 状态注入
    # 所以把 prefix 显式置空让 openai_compat 期望的 chat_path 退回 "/chat"
    real_app = _make_min_app()
    real_app.state.api_prefix = ""
    @real_app.post("/chat")
    async def _stub_chat():
        return {
            "id": "stub-1",
            "model": "stub",
            "content": "stub reply",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    transport = ASGITransport(app=real_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4",
                "messages": [{"role": "user", "content": "hi"}],
                "temperature": 0.5,
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    # OpenAI standard fields
    assert body["object"] == "chat.completion"
    assert body["model"] == "stub"
    assert body["choices"][0]["message"]["content"] == "stub reply"
    # vendor extension always present even when no RAG
    assert "agent_jojo" in body
    assert body["agent_jojo"]["rag_used"] is False
