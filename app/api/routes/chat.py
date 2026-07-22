"""对话 API：非流式与流式输出。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from loguru import logger
from openai import AsyncOpenAI

from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.config import get_settings
from app.core.intent.recognizer import IntentRecognizer, IntentResult
from app.infrastructure.llm.model_router import ModelConfig, ModelRouter
from app.infrastructure.trace.tracer import Tracer
from app.models.schemas import ChatMessage, ChatRequest, ChatResponse

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["chat"]
)

_tracer = Tracer()
_intent = IntentRecognizer()

# 模型路由器单例：避免每个请求都重建 AsyncOpenAI 客户端与熔断器。
# 配置变更（如轮换 key、重启服务）才会重新构建，常规运行下是稳态。
_router_singleton: ModelRouter | None = None


def _get_router() -> ModelRouter:
    """懒加载获取模型路由器单例。"""
    global _router_singleton
    if _router_singleton is None:
        settings = get_settings()
        if not settings.openai_api_key:
            raise HTTPException(
                status_code=503,
                detail="未配置 OPENAI_API_KEY，无法调用模型",
            )
        cfg = ModelConfig(
            model_id=settings.openai_model,
            api_key=settings.openai_api_key,
            base_url=settings.openai_api_base or None,
            priority=0,
            weight=1.0,
        )
        _router_singleton = ModelRouter([cfg])
    return _router_singleton


def _build_router() -> ModelRouter:
    """兼容旧调用：返回路由器单例。"""
    return _get_router()


# D1 step 2 / Route D：chat 端点的 LangGraph 编排路径单例
_langgraph_singleton: Any = None


def _get_langgraph() -> Any:
    """懒加载 LangGraphOrchestrator（包 AgentOrchestrator）。

    复用 orchestrator.py 的 _get_orchestrator()，避免重复构造 ModelRouter /
    工具注册表 / 熔断器。"""
    global _langgraph_singleton
    if _langgraph_singleton is None:
        from app.api.routes.orchestrator import _get_orchestrator
        from app.core.agent.langgraph_adapter import LangGraphOrchestrator

        _langgraph_singleton = LangGraphOrchestrator(_get_orchestrator())
    return _langgraph_singleton


async def _try_rag_path(
    request: Request,
    user_text: str,
    history: list[ChatMessage],
) -> ChatResponse | None:
    """尝试走 RAG 链路：检索 → 重排 → 生成。失败/无相关文档时返回 None 让调用方走原路径。"""
    settings = get_settings()
    if not settings.rag_enabled:
        return None
    retriever = getattr(request.app.state, "retriever", None)
    reranker = getattr(request.app.state, "reranker", None)
    generator = getattr(request.app.state, "rag_generator", None)
    if retriever is None or reranker is None or generator is None:
        return None

    try:
        # 1) 检索
        results = await retriever.retrieve(
            user_text, top_k=settings.rag_top_k_retrieve, mode="hybrid"
        )
        if not results:
            logger.info("RAG 检索无结果，fallback 普通对话")
            return None
        # 1.5) 最低相关度阈值：低于阈值判为"问题与知识库无关"，fallback 避免胡答
        top_score = max(r.score for r in results)
        if top_score < settings.rag_min_score:
            logger.info(
                "RAG 召回最高分 {:.3f} < 阈值 {}，fallback 普通对话",
                top_score,
                settings.rag_min_score,
            )
            return None
        # 2) 重排
        reranked = await reranker.rerank(user_text, results, top_k=settings.rag_top_k_rerank)
        if not reranked:
            return None
        # 3) 生成
        rag_resp = await generator.generate(user_text, reranked, [m.model_dump() for m in history])
        return ChatResponse(
            id=str(uuid.uuid4()),
            model=rag_resp.model or settings.openai_model,
            content=rag_resp.answer,
            trace_id=None,
            usage=None,
            citations=rag_resp.citations,
            retrieved_chunks=rag_resp.raw_contexts,
            rag_used=True,
        )
    except Exception as exc:
        logger.exception("RAG 路径失败，fallback 普通对话: {}", exc)
        return None



def _should_use_rag(
    payload: ChatRequest,
    intent: IntentResult,
) -> bool:
    """决定本次请求是否走 RAG。

    优先级：
      1. client.use_rag=True  → 强制走
      2. client.use_rag=False → 强制不走（覆盖意图推断）
      3. client.use_rag=None  → 默认走 RAG；意图强信号证明是闲聊/客套时跳过
         （intent="问答" + sub="闲聊" + conf > 0.5）

    RAG 检索代价 < 150ms / 请求；无相关 doc 时 _try_rag_path 自动 fallback。
    用户预期"上传文档后问什么都该有上下文"——auto-gate 与此体验不一致，
    故放宽到几乎总是尝试 RAG（之前用强 intent 阈值，把 "前端趋势" conf 0.25
    这种无命中关键字的 query 排除掉了）。
    """
    if payload.use_rag is True:
        return True
    if payload.use_rag is False:
        return False
    # auto：默认走 RAG；意图强信号是闲聊时跳过（避免打招呼也耗 150ms）
    if (
        intent.intent == "问答"
        and intent.sub_intent == "闲聊"
        and intent.confidence > 0.5
    ):
        return False
    return True



@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="非流式对话（含自动门 RAG）",
    description=(
        "主对话端点。\n\n"
        "- **RAG 自动门**：client.use_rag=None 时按意图识别自动判定是否走 RAG "
        "（文档意图或知识问答高置信度）\n"
        "- **响应字段**：citations 仅 RAG 路径触发时填充；retrieved_chunks 携带召回 chunk 调试"
    ),
    responses={
        200: {"description": "成功（含 chat 完整 JSON，含可选 citations）"},
        401: {"description": "未通过 API key 鉴权"},
        422: {"description": "请求 schema 校验失败"},
        500: {"description": "后端处理失败"},
        429: {"description": "rate limit 超限"},
    },
)
async def chat(request: Request, payload: ChatRequest) -> ChatResponse:
    """非流式对话：先尝试 RAG 路径（命中相关文档则带引用），无相关文档时 fallback 普通 LLM 对话。"""
    trace_id = str(uuid.uuid4())
    span = _tracer.start_trace(trace_id, "chat")

    try:
        user_text = payload.messages[-1].content if payload.messages else ""
        history = payload.messages[:-1] if payload.messages else []

        # D1 step 2：CHAT_DEFAULT_MODE=langgraph 时走 LangGraph 编排
        settings = get_settings()
        if settings.chat_default_mode == "langgraph":
            from app.core.agent.orchestrator import IntentContext

            lg = _get_langgraph()
            session_id = (
                payload.session_id
                if hasattr(payload, "session_id") and payload.session_id
                else str(uuid.uuid4())
            )
            intent_ctx = IntentContext()  # 底层会跑自己的 intent 识别
            lg_resp = await lg.ainvoke(
                user_text, session_id=session_id, intent=intent_ctx
            )
            _tracer.end_span(
                span,
                result={
                    "mode": "langgraph",
                    "underlying_mode": lg_resp.mode_used,
                    "answer_len": len(lg_resp.answer),
                },
            )
            return ChatResponse(
                id=str(uuid.uuid4()),
                model=settings.openai_model or "langgraph",
                content=lg_resp.answer,
                trace_id=lg_resp.trace_id,
                usage=None,
                citations=None,
                retrieved_chunks=None,
                rag_used=False,  # TODO: 从 lg_resp.steps 推断
            )

        # 意图识别（用于 RAG 触发 + 普通对话的澄清注入）
        intent = await _intent.recognize(user_text)
        clarify = await _intent.clarify(user_text, intent)
        logger.info(
            "意图 intent={} conf={} sub={}",
            intent.intent,
            intent.confidence,
            intent.sub_intent,
        )

        # 路径 1：RAG 链路（use_rag 显式开 OR 意图自动门命中）
        if _should_use_rag(payload, intent):
            rag_response = await _try_rag_path(request, user_text, history)
            if rag_response is not None:
                rag_response.trace_id = trace_id
                chunk_count = len(rag_response.retrieved_chunks or [])
                _tracer.end_span(span, result={"mode": "rag", "chunks": chunk_count})
                return rag_response
            logger.info("RAG 未命中，fallback 普通对话")

        # 路径 2：普通 LLM 对话（无 RAG 命中时 fallback）
        router_llm = _build_router()
        messages = [m.model_dump() for m in payload.messages]
        if clarify and intent.confidence < _intent.confidence_threshold:
            messages.append(
                {
                    "role": "system",
                    "content": f"（系统提示：{clarify}）",
                }
            )

        resp = await router_llm.chat(
            messages,
            model_preference=payload.model,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            # Stage 1：把 trace_id + tracer 传给 router，让 model/tokens/cost/latency 记录到 span
            trace_id=trace_id,
            tracer=_tracer,
        )

        _tracer.end_span(
            span,
            result={"model": resp.model_id, "usage": resp.usage, "mode": "fallback_llm"},
        )

        return ChatResponse(
            id=str(uuid.uuid4()),
            model=resp.model_id,
            content=resp.content,
            trace_id=trace_id,
            usage=resp.usage,
            rag_used=False,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("chat 失败: {}", exc)
        _tracer.end_span(span, error=str(exc))
        raise HTTPException(status_code=500, detail=f"对话失败: {exc!s}") from exc


async def _stream_generator(
    request: ChatRequest,
    trace_id: str,
) -> AsyncIterator[bytes]:
    """SSE 风格流：每行 data: {json}\\n\\n。"""
    settings = get_settings()
    if not settings.openai_api_key:
        payload = json.dumps({"error": "未配置 API Key"}, ensure_ascii=False).encode()
        yield b"data: " + payload + b"\n\n"
        return

    client = AsyncOpenAI(
        api_key=settings.openai_api_key,
        base_url=settings.openai_api_base or None,
        timeout=httpx.Timeout(600.0, connect=30.0),
    )
    messages = [m.model_dump() for m in request.messages]
    model = request.model or settings.openai_model

    try:
        stream = await client.chat.completions.create(
            model=model,
            messages=messages,  # type: ignore[arg-type]
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            stream=True,
        )
        async for chunk in stream:  # type: ignore[union-attr]
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta

            # 兼容 reasoning model (qwen3.5、deepseek-r1、o1 等):
            # - 思考内容在 delta.reasoning
            # - 实际回答在 delta.content
            # ollama OpenAI 兼容端点**忽略 think:false**,所以 reasoning 仍会回流
            # 策略:content 优先;若只有 reasoning,把它当 content 推(避免前端收空)
            content = delta.content or None
            reasoning = getattr(delta, "reasoning", None) or None

            if content:
                event = {"content": content, "trace_id": trace_id}
                yield b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
            elif reasoning:
                # qwen3.5/ds-r1:content 永远空,reasoning 才是真正的回答
                # 把它当 content 推,前端能正常渲染
                event = {"content": reasoning, "trace_id": trace_id, "reasoning": True}
                yield b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        yield b"data: " + json.dumps({"done": True}, ensure_ascii=False).encode() + b"\n\n"
    except Exception as exc:
        logger.exception("chat_stream 失败: {}", exc)
        yield b"data: " + json.dumps({"error": str(exc)}, ensure_ascii=False).encode() + b"\n\n"


@router.post("/chat/stream")
async def chat_stream(request: ChatRequest) -> StreamingResponse:
    """流式输出（Server-Sent Events 兼容格式）。"""
    trace_id = str(uuid.uuid4())
    span = _tracer.start_trace(trace_id, "chat_stream")
    _tracer.end_span(span, result={"mode": "stream"})

    return StreamingResponse(
        _stream_generator(request, trace_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Trace-Id": trace_id,
        },
    )
