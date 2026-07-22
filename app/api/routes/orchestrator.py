"""编排器路由:把 AgentOrchestrator 暴露成 HTTP endpoint,供 web_agent.py 调用测试。

设计要点:
- 懒加载单例:首次请求才拼装 5 个 Adapter + 收集工具,后续直接复用
- 复用 chat.py 的 ModelRouter 单例:共享 AsyncOpenAI 客户端 + 熔断器 + 重试
- 工具聚合:HR Agent + CS Agent 的 _registry.get_all_tools() 全部摊平
- 任一业务 Agent 构造失败不阻塞:仅跳过该 Agent 的工具(降级)
- 没配 OPENAI_API_KEY 时直接 503,与 chat.py / agents.py 语义一致
"""

from __future__ import annotations

import dataclasses

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger

from app.agents.cs_agent.agent import CustomerServiceAgent
from app.agents.hr_agent.agent import HRAgent
from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.api.routes.chat import _get_router
from app.config import get_settings
from app.core.agent.adapters import (
    InMemoryMemoryManager,
    ModelRouterAdapter,
    SettingsConfigAdapter,
    ToolRegistryAdapter,
    TracerAdapter,
)
from app.core.agent.orchestrator import AgentOrchestrator, IntentContext
from app.core.tools.base import BaseTool
from app.infrastructure.trace.tracer import Tracer
from app.models.schemas import (
    EvaluationReportDTO,
    IntentContextDTO,
    OrchestratorInvokeRequest,
    OrchestratorInvokeResponse,
    ReflectionReportDTO,
)

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["orchestrator"]
)

# 编排器单例:首次访问时构建,后续请求直接复用(共享 HTTP 连接池 + 熔断器)
_orchestrator_singleton: AgentOrchestrator | None = None
# 单独保留 TracerAdapter 引用:响应时需要从它的 _events 队列里 drain 本次 trace 的事件
_tracer_adapter_singleton: TracerAdapter | None = None


def _collect_tools(llm_router) -> list[BaseTool]:
    """聚合 HR + CS Agent 的工具;任一 Agent 构造失败时跳过该 Agent,不阻塞整体。

    业务 Agent 构造需要 model_router(基类用来 LLM 决策,虽然我们只取工具不跑它),
    这里给一个真实 router 进去更安全,即便后续有 Agent 在 __init__ 里调 LLM 也不至于 NoneType。
    """
    tools: list[BaseTool] = []
    for cls in (HRAgent, CustomerServiceAgent):
        try:
            agent = cls(model_router=llm_router)  # type: ignore[arg-type]
            tools.extend(agent._registry.get_all_tools())
        except Exception as exc:  # noqa: BLE001
            logger.warning("业务 Agent [{}] 工具收集失败,跳过: {}", cls.__name__, exc)
    return tools


def _get_orchestrator() -> AgentOrchestrator:
    """懒加载获取编排器单例(首次访问时构建,后续直接复用)。"""
    global _orchestrator_singleton, _tracer_adapter_singleton
    if _orchestrator_singleton is not None:
        return _orchestrator_singleton

    try:
        llm_router = _get_router()  # 复用 chat.py 的 ModelRouter 单例
    except HTTPException:
        # chat.py 在没配 OPENAI_API_KEY 时会 raise 503,这里透传
        raise

    settings = get_settings()
    tools = _collect_tools(llm_router)
    tool_names = [t.name for t in tools]
    logger.info(
        "编排器初始化: tools={} ({} 个)",
        tool_names[:5] + (["..."] if len(tool_names) > 5 else []),
        len(tool_names),
    )

    _tracer_adapter_singleton = TracerAdapter(Tracer())  # 独立 Tracer 实例
    _orchestrator_singleton = AgentOrchestrator(
        config=SettingsConfigAdapter(settings),
        model_router=ModelRouterAdapter(llm_router),
        memory_manager=InMemoryMemoryManager(),
        tool_registry=ToolRegistryAdapter(tools),
        tracer=_tracer_adapter_singleton,
    )
    return _orchestrator_singleton


@router.post("/orchestrator/invoke", response_model=OrchestratorInvokeResponse)
async def invoke_orchestrator(
    payload: OrchestratorInvokeRequest,
) -> OrchestratorInvokeResponse:
    """调用 AgentOrchestrator 跑一次完整编排,返回 AgentResponse 全量 + 事件流。

    链路:HTTP → invoke_orchestrator → AgentOrchestrator.run →
          [可选 _run_plan_execute → (失败时降级) _run_react] →
          [可选 _run_reflection] → _evaluator.evaluate → AgentResponse

    性能:ReAct 单跑 3~10s;plan_execute 模式含重规划时可达 30s+;前端请配 spinner。
    """
    orch = _get_orchestrator()

    # 把 DTO 转成 orchestrator 内部的 dataclass
    # 注意:preferred_mode 是 None 时让 orchestrator 走 payload.mode
    intent: IntentContext | None = None
    if payload.intent is not None:
        intent = IntentContext(
            intent=payload.intent.intent,
            confidence=payload.intent.confidence,
            slots=payload.intent.slots,
            preferred_mode=payload.intent.preferred_mode,  # type: ignore[arg-type]
            allowed_tools=payload.intent.allowed_tools,
        )

    resp = await orch.run(
        user_input=payload.query,
        session_id=payload.session_id,
        mode=payload.mode,
        intent=intent,
    )

    # ── dataclass → DTO 转换 ──
    intent_dto = IntentContextDTO(
        intent=resp.intent.intent,
        confidence=resp.intent.confidence,
        slots=resp.intent.slots,
        preferred_mode=resp.intent.preferred_mode,
        allowed_tools=resp.intent.allowed_tools,
    )
    eval_dto: EvaluationReportDTO | None = None
    if resp.evaluation is not None:
        # EvaluationReport 有 to_dict()(已在 agents.py:160 验证)
        eval_dto = EvaluationReportDTO(**resp.evaluation.to_dict())
    refl_dto: ReflectionReportDTO | None = None
    if resp.reflection is not None:
        # ReflectionReport 没 to_dict(),用 dataclasses.asdict 兜底
        refl_dto = ReflectionReportDTO(**dataclasses.asdict(resp.reflection))

    # drain 本次 trace 的事件,避免并发请求间串扰
    events: list[dict] = []
    if _tracer_adapter_singleton is not None:
        events = _tracer_adapter_singleton.drain_events(resp.trace_id)

    return OrchestratorInvokeResponse(
        answer=resp.answer,
        mode_used=resp.mode_used,
        success=resp.success,
        trace_id=resp.trace_id,
        intent=intent_dto,
        steps=resp.steps,
        reflection=refl_dto,
        evaluation=eval_dto,
        error=resp.error,
        degraded=resp.degraded,
        events=events,
    )
