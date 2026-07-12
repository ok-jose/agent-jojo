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

Stage 1 增强:
- TracerAdapter.log_event 直接写到真实 Tracer 的 span（不再只存内存）
- 新增 trace context（contextvars）：让 _RouterLLMShim.acomplete 能拿到当前 trace_id + tracer
- 这样 ModelRouter.chat 可以记录 model/tokens/cost/latency 到 span 里
"""

from __future__ import annotations

import contextvars
import logging
import uuid
from typing import Any

from app.config import Settings
from app.core.tools.base import BaseTool
from app.infrastructure.llm.model_router import ModelRouter
from app.infrastructure.trace.tracer import Tracer, TraceSpan

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Trace 上下文（contextvars）：让 ModelRouter 链路能在 acomplete 时拿到当前 trace_id
# ---------------------------------------------------------------------------
# 由 TracerAdapter.start_span 写入，end_span 重置。
# shim.acomplete 读取，传给 router.chat（这样 model_router 才能记录结构化 span）。

_current_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "jojo_current_trace_id", default=None
)
_current_tracer_var: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "jojo_current_tracer",
    default=None,
)


def bind_current_trace(trace_id: str, tracer: Any) -> tuple[contextvars.Token, contextvars.Token]:
    """把 trace context 绑到当前 async task（orchestrator.run 开始时调用）。"""
    return (
        _current_trace_id_var.set(trace_id),
        _current_tracer_var.set(tracer),
    )


def unbind_current_trace(token: tuple[contextvars.Token, contextvars.Token]) -> None:
    """解绑 trace context（orchestrator.run 结束时调用，含异常路径）。"""
    t1, t2 = token
    try:
        _current_trace_id_var.reset(t1)
    except ValueError:
        pass  # 跨 context 时 reset 会抛，吞掉
    try:
        _current_tracer_var.reset(t2)
    except ValueError:
        pass


def get_current_trace() -> tuple[str | None, Any]:
    """shim.acomplete 调用：返回 (trace_id, tracer) 元组。"""
    return _current_trace_id_var.get(), _current_tracer_var.get()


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

    Stage 1：通过 contextvars 拿到当前 trace_id + tracer，传给 router.chat。
    """

    def __init__(self, router: ModelRouter, purpose: str) -> None:
        self._router = router
        self._purpose = purpose  # react / planner / reflection:留口子做用途区分

    async def acomplete(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        trace_id, tracer = get_current_trace()
        resp = await self._router.chat(
            messages,
            trace_id=trace_id,
            tracer=tracer,
            **kwargs,
        )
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

    async def get_relevant(self, session_id: str, query: str, limit: int = 8) -> list[str]:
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
        bucket.append({"role": role, "content": content, "metadata": metadata or {}})
        # 截断防爆:超过 max_turns 砍掉最早的
        if len(bucket) > self._max:
            self._store[session_id] = bucket[-self._max :]


# ---------------------------------------------------------------------------
# ToolRegistry 适配器
# ---------------------------------------------------------------------------
class ToolRegistryAdapter:
    """把 BaseTool 列表摊平为 orchestrator.ToolRegistry 协议。

    编排器只需要两件事:
    - 列出工具名(用于 allowed_tools 过滤 / ReAct prompt 注入)
    - 按名调用工具(ReAct Action 步骤)

    这里不挑"业务 Agent"概念——路由层负责从哪些 Agent 拿工具、传进来。

    Stage 1：invoke 时如果当前 context 有活跃 trace，自动开 tool.invoke 子 span
    （含 tool_name / latency_ms / success / error）。不动 ToolRegistry Protocol，
    让 ReActAgent / Planner 等调用方零改动。
    """

    def __init__(self, tools: list[BaseTool]) -> None:
        # 用 dict 摊平,同名工具后者覆盖前者(避免重复 key)
        self._tools: dict[str, BaseTool] = {}
        for t in tools:
            self._tools[t.name] = t

    def list_tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    async def invoke(self, name: str, arguments: dict[str, Any]) -> str:
        # Stage 1：从 contextvars 拿当前 trace 上下文
        trace_id, tracer = get_current_trace()
        span = None
        if trace_id and tracer is not None:
            span = tracer.start_child_span(
                trace_id,
                "tool.invoke",
                attributes={
                    "tool_name": name,
                    "arg_count": len(arguments) if arguments else 0,
                    # argument 摘要（避免大对象塞 span），最多 200 字
                    "arg_preview": _truncate_preview(arguments),
                },
            )

        tool = self._tools.get(name)
        if tool is None:
            if span is not None:
                tracer.set_attributes(span, {"success": False, "error": "unknown_tool"})
                tracer.end_span(span, error=f"unknown tool: {name}")
            return f"[error] unknown tool: {name}"

        try:
            # BaseTool 抽象方法是 execute(BaseTool 本身没有 aexecute)
            import time as _time

            t0 = _time.perf_counter()
            result = await tool.execute(**arguments)
            latency_ms = round((_time.perf_counter() - t0) * 1000, 2)
            output_str = str(result) if result is not None else ""
            if span is not None:
                tracer.set_attributes(
                    span,
                    {
                        "success": True,
                        "latency_ms": latency_ms,
                        "output_length": len(output_str),
                        "output_preview": _truncate_preview(output_str),
                    },
                )
                tracer.end_span(span)
            return output_str
        except Exception as e:  # noqa: BLE001
            logger.exception("工具 [%s] 执行失败", name)
            if span is not None:
                tracer.set_attributes(span, {"success": False, "error": str(e)})
                tracer.end_span(span, error=str(e))
            return f"[error] {name} failed: {e!s}"


def _truncate_preview(obj: Any, limit: int = 200) -> str:
    """把对象压成单行字符串预览，避免大对象塞 span（最多 200 字）。"""
    if obj is None:
        return ""
    try:
        s = repr(obj) if not isinstance(obj, str) else obj
        s = s.replace("\n", " ").replace("\r", " ")
        return s[:limit] + ("…" if len(s) > limit else "")
    except Exception:  # noqa: BLE001
        return f"<unrepr: {type(obj).__name__}>"


# ---------------------------------------------------------------------------
# Tracer 适配器
# ---------------------------------------------------------------------------
class TracerAdapter:
    """桥接 orchestrator.Tracer(Protocol) ↔ infra.Tracer (Stage 1 升级版)。

    Stage 1 改进:
    - start_span 的 attributes 直接传给真实 Tracer（不再用旁路表）
    - log_event 写到真实 Tracer 的 span（通过 trace_id 找当前 span）
    - 自动维护 trace context（contextvars）：让 ModelRouter.shim 能拿到当前 trace_id
    - 保留 _events 列表 + drain_events 兼容老调用方（orchestrator 路由层）
    """

    def __init__(self, real_tracer: Tracer) -> None:
        self._t = real_tracer
        # trace_id -> 当前活跃 span 的映射；log_event 用它定位事件归属
        self._current_span: dict[str, TraceSpan] = {}
        # 兼容老调用方（drain_events）
        self._events: list[dict[str, Any]] = []

    def new_trace_id(self) -> str:
        return str(uuid.uuid4())

    def start_span(
        self,
        name: str,
        trace_id: str,
        attributes: dict[str, Any] | None = None,
    ) -> TraceSpan:
        span = self._t.start_trace(trace_id, name, attributes=attributes or {})
        self._current_span[trace_id] = span
        # 把 trace_id 绑到当前 async task，让 shim.acomplete 能读到
        self._ctx_token = bind_current_trace(trace_id, self._t)
        return span

    def end_span(
        self,
        span: TraceSpan,
        error: BaseException | None = None,
    ) -> None:
        self._t.end_span(
            span,
            error=str(error) if error is not None else None,
        )
        # 清理 current_span（如果这是 trace 的最后一个 span）
        for tid, s in list(self._current_span.items()):
            if s is span:
                del self._current_span[tid]
                break
        # 解绑 trace context
        if hasattr(self, "_ctx_token"):
            unbind_current_trace(self._ctx_token)
            delattr(self, "_ctx_token")

    def log_event(
        self,
        trace_id: str,
        name: str,
        payload: dict[str, Any],
    ) -> None:
        # 写到真实 Tracer 的当前 span（关键升级点）
        span = self._current_span.get(trace_id)
        if span is not None:
            self._t.add_event(span, name, payload)
        # 同步保留内存副本（drain_events 兼容老调用方）
        self._events.append({"trace_id": trace_id, "name": name, "payload": payload})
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
