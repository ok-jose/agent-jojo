"""OpenAI /v1/chat/completions 兼容端点。

用途：让 agent-jojo 后端能接 CopilotKit / LangGraph / 其他任意 OpenAI 兼容 client
（不修改现有 /chat 与 /api 主链路）。

桥接策略（最小改动原则）：
- 不重写 chat 业务逻辑，接到 /v1/chat/completions 时通过 httpx ASGITransport
  直接转发到 /chat（同一个 FastAPI app 实例内部 hop），无 HTTP 出口开销。
- /chat 仍是 RAG + 路由 + 流式 + trace 的 single source of truth。

OpenAI ChatCompletion 字段映射：
  model       → ChatRequest.model
  messages    → ChatRequest.messages
  temperature → ChatRequest.temperature
  max_tokens  → ChatRequest.max_tokens
  （其它 OpenAI 字段如 top_p / frequency_penalty / stop / n 等不在我们支持范围，
   extra="ignore" 静默丢弃，避免客户端卡严格 schema）

RAG 行为：
  OpenAI 客户端不传 use_rag → ChatRequest.use_rag=None → 走意图自动门
  （doc / knowledge-qa 类问题自动 RAG，纯闲聊直接 LLM）

厂商扩展字段（OpenAI 标准 schema 外）：
  choices[0].message.content 外，把 citations / retrieved_chunks / trace_id / rag_used
  塞进顶层 agent_jojo 字段，便于 CopilotKit / 调试工具读取。
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, ConfigDict

from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.models.schemas import ChatMessage, ChatRequest

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["openai-compat"]
)


class OpenAIChatRequest(BaseModel):
    """OpenAI /v1/chat/completions 请求（permissive — 严格之外的字段静默丢弃）。"""

    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[dict[str, Any]]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stream: bool | None = False
    stop: str | list[str] | None = None
    n: int | None = 1
    presence_penalty: float | None = None
    frequency_penalty: float | None = None


# ---------------------------------------------------------------------------
# 转换函数（可单测）
# ---------------------------------------------------------------------------
def _openai_to_internal(openai_req: OpenAIChatRequest) -> ChatRequest:
    """OpenAI request → agent-jojo ChatRequest。

    边界处理：
    - 过滤 messages 中 content=None 项（OpenAI tool_calls-only 消息的形态）
    - temperature 默认 0.7（与现有 ChatRequest 一致）
    - use_rag=None 触发意图自动门
    """
    msgs = [
        ChatMessage(role=m["role"], content=m.get("content") or "")
        for m in openai_req.messages
        if m.get("content") is not None
    ]
    return ChatRequest(
        messages=msgs,
        model=openai_req.model,
        temperature=openai_req.temperature if openai_req.temperature is not None else 0.7,
        max_tokens=openai_req.max_tokens,
        use_rag=None,
    )


def _internal_to_openai(
    chat_resp_json: dict[str, Any], requested_model: str
) -> dict[str, Any]:
    """ChatResponse JSON → OpenAI ChatCompletion JSON。

    顶层保留 OpenAI 标准字段；agent-jojo 厂商扩展放顶层 agent_jojo 字段。
    """
    return {
        "id": chat_resp_json.get("id") or f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": chat_resp_json.get("model") or requested_model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": chat_resp_json.get("content", ""),
                },
                "finish_reason": "stop",
            }
        ],
        "usage": chat_resp_json.get("usage") or {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "agent_jojo": {
            "trace_id": chat_resp_json.get("trace_id"),
            "rag_used": bool(chat_resp_json.get("rag_used", False)),
            "citations": chat_resp_json.get("citations") or [],
            "retrieved_chunks": chat_resp_json.get("retrieved_chunks") or [],
        },
    }


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------
@router.post("/v1/chat/completions")
async def openai_chat_completions(
    request: Request,
    payload: OpenAIChatRequest,
) -> dict[str, Any]:
    """OpenAI 兼容的对话端点。

    行为：
    - 拒绝 stream=true（v0 暂未支持）
    - 拒绝 n>1（保留代码简单，给清楚错误）
    - 其它忽略字段（top_p / stop / presence_penalty 等）静默丢弃
    """
    if payload.stream:
        raise HTTPException(
            status_code=400,
            detail="stream 暂未支持，请客户端关闭 stream 或等待 WebSocket milestone",
        )
    if payload.n and payload.n > 1:
        raise HTTPException(
            status_code=400,
            detail=f"n>1 未实现 (收到 n={payload.n})",
        )
    if not payload.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")

    # 边界 case：客户端发的是单条 assistant 消息（无 user）
    roles = {m["role"] for m in payload.messages if m.get("content") is not None}
    if "user" not in roles and "system" not in roles:
        # 整段消息里没有任何 user/system 等触发查询的，自然终结
        logger.warning("OpenAI request 无 user/system message: roles={}", roles)

    chat_req = _openai_to_internal(payload)

    # ASGITransport 同 app 内 hop，零网络出口开销。
    # /chat 实际路径是 settings.api_prefix + "/chat"，运行时拼，测试用最小 app 时是 "/chat"。
    api_prefix = (
        request.app.state.api_prefix
        if hasattr(request.app.state, "api_prefix")
        else "/api/v1"
    )
    chat_path = f"{api_prefix.rstrip('/')}/chat"
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        upstream = await c.post(chat_path, json=chat_req.model_dump())

    if upstream.status_code != 200:
        # /chat 报错时把 body 透传给 OpenAI 客户端，方便调试
        logger.error(
            "/chat hop 失败 status={} body={}",
            upstream.status_code,
            upstream.text[:300],
        )
        raise HTTPException(
            status_code=upstream.status_code,
            detail=f"内部 chat 失败: {upstream.text[:500]}",
        )

    return _internal_to_openai(upstream.json(), requested_model=payload.model)
