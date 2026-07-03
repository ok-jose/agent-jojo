"""AgentOrchestrator 的 5 个 Protocol 适配器。

为什么需要这一层:
- AgentOrchestrator 只依赖 5 个 Protocol(config / model_router / memory / tool / tracer)
- 真实基础设施(Settings、ModelRouter、BaseTool 列表、Tracer)签名与 Protocol 有差异
- 这一层做 1-1 包装 + 签名桥接,让编排器可以用真实组件跑起来,而不用动编排器/基础设施代码

设计要点:
- 每个 Adapter 都只做"翻译",不掺业务逻辑
- Memory 暂时用进程内 dict(后续可换 Redis / 向量库)
- Tracer Adapter 自己维护 log_event 队列(现有 Tracer 没有 log_event 方法)
- ModelRouter Adapter 提供一个 shim,把 chat(...) 包成 acomplete(...)
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from app.config import Settings
from app.core.tools.base import BaseTool
from app.infrastructure.llm.model_router import ModelRouter
from app.infrastructure.trace.tracer import Tracer, TraceSpan

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OrchestratorConfig 适配器
# ---------------------------------------------------------------------------
class SettingsConfigAdapter:
    """把 pydantic Settings 包装成 OrchestratorConfig.get(key, default) 协议。

    orchestrator.py:170 会用 config.get("evaluator_settings") 拿到 settings.evaluator 这个对象;
    其他键(react_max_steps / max_replan_attempts / reflection_min_quality)也通过 get() 读。
    """

    def __init__(self, settings: Settings) -> None:
        self._s = settings

    def get(self, key: str, default: Any = None) -> Any:
        if key == "evaluator_settings":
            # orchestrator 期望一个带 .pass_score / .min_answer_length 等字段的对象;
            # Settings.evaluator 本身就是 EvaluatorSettings 实例,字段齐,直接返回。
            return getattr(self._s, "evaluator", None)
        return getattr(self._s, key, default)


# ---------------------------------------------------------------------------
# ModelRouter 适配器
# ---------------------------------------------------------------------------
class _RouterLLMShim:
    """把 ModelRouter.chat(messages) -> LLMResponse 包装成 acomplete(messages) -> str。

    orchestrator 内部 _LLMAdapter 优先找 acomplete,找不到才退到 complete。
    shim 直接提供 acomplete,走 ModelRouter 的熔断 + 重试 + 降级全套能力。
    """

    def __init__(self, router: ModelRouter, purpose: str) -> None:
        self._router = router
        self._purpose = purpose  # react / planner / reflection:留口子做用途区分

    async def acomplete(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        resp = await self._router.chat(messages, **kwargs)
        return resp.content or ""


class ModelRouterAdapter:
    """桥接 ModelRouter(infra 层) ↔ orchestrator.ModelRouter(Protocol)。

    真实 router 没有 get_llm(purpose) 这种"按用途分发"的接口(它本来就只有一路),
    这里返回的 shim 仅靠 purpose 字段做日志/统计区分,实际仍调同一份 router。
    """

    def __init__(self, router: ModelRouter) -> None:
        self._router = router

    def get_llm(self, purpose: str) -> _RouterLLMShim:
        return _RouterLLMShim(self._router, purpose)


# ---------------------------------------------------------------------------
# MemoryManager 适配器(进程内字典,重启清空,只用于测试编排器链路)
# ---------------------------------------------------------------------------
class InMemoryMemoryManager:
    """dict[session_id, list[message_dict]],最朴素的"短期记忆"实现。

    后续要支持多轮对话的"长期记忆"或"语义召回",再替换为 Redis / 向量库实现。
    """

    def __init__(self, max_turns: int = 50) -> None:
        self._store: dict[str, list[dict[str, Any]]] = {}
        self._max = max_turns

    async def get_relevant(
        self, session_id: str, query: str, limit: int = 8
    ) -> list[str]:
        """返回最近 limit 条消息的 'role: content' 形式,作为 ReAct 的短期上下文。

        这里不做语义召回(query 没用上),简化实现。
        """
        msgs = self._store.get(session_id, [])[-limit:]
        return [f"{m['role']}: {m['content']}" for m in msgs]

    async def append_turn(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        bucket = self._store.setdefault(session_id, [])
        bucket.append(
            {"role": role, "content": content, "metadata": metadata or {}}
        )
        # 截断防爆:超过 max_turns 砍掉最早的
        if len(bucket) > self._max:
            self._store[session_id] = bucket[-self._max:]


# ---------------------------------------------------------------------------
# ToolRegistry 适配器
# ---------------------------------------------------------------------------
class ToolRegistryAdapter:
    """把 BaseTool 列表摊平为 orchestrator.ToolRegistry 协议。

    编排器只需要两件事:
    - 列出工具名(用于 allowed_tools 过滤 / ReAct prompt 注入)
    - 按名调用工具(ReAct Action 步骤)

    这里不挑"业务 Agent"概念——路由层负责从哪些 Agent 拿工具、传进来。
    """

    def __init__(self, tools: list[BaseTool]) -> None:
        # 用 dict 摊平,同名工具后者覆盖前者(避免重复 key)
        self._tools: dict[str, BaseTool] = {}
        for t in tools:
            self._tools[t.name] = t

    def list_tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    async def invoke(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"[error] unknown tool: {name}"
        try:
            # BaseTool 抽象方法是 execute(BaseTool 本身没有 aexecute)
            result = await tool.execute(**arguments)
            return str(result) if result is not None else ""
        except Exception as e:  # noqa: BLE001
            logger.exception("工具 [%s] 执行失败", name)
            return f"[error] {name} failed: {e!s}"


# ---------------------------------------------------------------------------
# Tracer 适配器
# ---------------------------------------------------------------------------
class TracerAdapter:
    """桥接 orchestrator.Tracer(Protocol) ↔ infra.Tracer。

    主要差异:
    - 协议:start_span(name, trace_id, attributes) → 真实:start_trace(trace_id, operation)
      调换参数顺序 + 丢掉 attributes(TraceSpan 无此字段,自己存)
    - 协议:end_span(span, error) → 真实:end_span(span, result, error)
      BaseException 内部 str() 化
    - 协议:log_event(trace_id, name, payload) → 真实 Tracer 没有此方法
      自己维护 in-memory 事件队列 + logger.debug
    """

    def __init__(self, real_tracer: Tracer) -> None:
        self._t = real_tracer
        self._events: list[dict[str, Any]] = []
        # attributes 是协议要求的字段,TraceSpan 没存;维护一个 id(span) → attrs 的旁路表
        self._span_attrs: dict[int, dict[str, Any]] = {}

    def new_trace_id(self) -> str:
        return str(uuid.uuid4())

    def start_span(
        self,
        name: str,
        trace_id: str,
        attributes: dict[str, Any] | None = None,
    ) -> TraceSpan:
        span = self._t.start_trace(trace_id, name)  # 调换参数顺序
        if attributes:
            self._span_attrs[id(span)] = attributes
        return span

    def end_span(
        self,
        span: TraceSpan,
        error: BaseException | None = None,
    ) -> None:
        # 真实 end_span 是 (span, result, error) 三参;这里 result 传 None
        self._t.end_span(
            span,
            result=None,
            error=str(error) if error is not None else None,
        )

    def log_event(
        self,
        trace_id: str,
        name: str,
        payload: dict[str, Any],
    ) -> None:
        self._events.append(
            {"trace_id": trace_id, "name": name, "payload": payload}
        )
        # 同步打印 debug 日志,便于线下排查
        logger.debug("orchestrator event trace=%s %s %s", trace_id, name, payload)

    def drain_events(self, trace_id: str | None = None) -> list[dict[str, Any]]:
        """取走事件:指定 trace_id 时只取该 trace 的;否则全部取走。

        路由层在响应前调用,确保 events 字段只反映本次请求,不会受并发干扰。
        """
        if trace_id is None:
            evs = self._events
            self._events = []
            return evs
        kept: list[dict[str, Any]] = []
        drained: list[dict[str, Any]] = []
        for e in self._events:
            (drained if e["trace_id"] == trace_id else kept).append(e)
        self._events = kept
        return drained
