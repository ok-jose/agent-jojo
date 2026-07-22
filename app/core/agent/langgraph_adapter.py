"""D1: LangGraph 图适配 AgentOrchestrator。

设计目标：
- 让 LangGraph SDK 作为 agent 框架的事实接入
- 不重写 AgentOrchestrator 业务逻辑，用 LangGraph 包一层
- 图节点 = 业务组件（intent recog / rag / llm / reflection）
- 状态字典流过每个节点；最终输出统一的 AgentResponse

D1 step 2: invoke() 真打底层 orchestrator.run()，不再返回 stub 占位。
Graph 节点保留显式顺序编码（intent → rag → reflection），方便后续
切真 StateGraph 时只换 _dispatch 实现。

invoke() 同步版本：兼容旧调用方；ainvoke() 异步真路径（chat.py 用）。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.core.agent.orchestrator import (
    AgentOrchestrator,
    AgentResponse,
    IntentContext,
)


@dataclass
class LangGraphState:
    """LangGraph 节点之间流动的状态字典。

    字段尽量保持基础类型 + 既有的 dataclass，避免 LangGraph 序列化压力。
    """

    query: str = ""
    intent: str = ""
    intent_confidence: float = 0.0
    rag_used: bool = False
    rag_response: dict[str, Any] | None = None
    final_answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    # D1 step 2: 携带底层 run() 的元数据
    underlying_trace_id: str | None = None
    reflection_score: float | None = None
    evaluation_passed: bool | None = None
    # 透传底层对象（response.reflection / response.evaluation 是 dataclass 实例）
    reflection_obj: Any | None = None
    evaluation_obj: Any | None = None

    def to_state_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "intent": self.intent,
            "intent_confidence": self.intent_confidence,
            "rag_used": self.rag_used,
            "rag_response": self.rag_response,
            "final_answer": self.final_answer,
            "citations": list(self.citations),
            "error": self.error,
            "underlying_trace_id": self.underlying_trace_id,
            "reflection_score": self.reflection_score,
            "evaluation_passed": self.evaluation_passed,
            # reflection_obj / evaluation_obj 不进 dict（不是基础类型）
        }


class LangGraphOrchestrator:
    """LangGraph StateGraph 包 AgentOrchestrator。

    现在这版本：
    - 同步 invoke() 保留向后兼容；真干活走 ainvoke()
    - ainvoke() 调底层 AgentOrchestrator.run(mode="react") 拿真实结果
    - 把结果塞进 LangGraphState 维护图视角的字段
    - 返回的 AgentResponse 仍带 mode_used="langgraph"，便于 trace 区分路径

    后续 D1 step 3 起切真 StateGraph：
    - 用 langgraph.graph.StateGraph 替代 _node_order 列表
    - 每个 node 函数从 method 改成 module-level（picklable）
    - 节点内调底层组件（不再直接走 orchestrator.run）
    """

    NODE_ORDER = ("node_intent", "node_rag", "node_reflection")

    def __init__(self, underlying: AgentOrchestrator) -> None:
        self._underlying = underlying

    async def ainvoke(
        self,
        query: str,
        session_id: str = "default",
        intent: IntentContext | None = None,
    ) -> AgentResponse:
        """异步真路径：跑底层 orchestrator + 包 LangGraphState + 返回 langgraph 标记的响应。"""
        intent_ctx = intent or IntentContext()
        state = LangGraphState(query=query)

        # Node 1: intent（intent 可由调用方传；否则用底层 run() 里默认）
        try:
            self._node_intent(state, intent=intent_ctx)
        except Exception as exc:  # noqa: BLE001
            state.error = f"node_intent: {exc!s}"

        # Node 2/3: 真打底层 orchestrator（它在内部已经跑 intent/rag/reflection/eval 全套）
        # 这里把它当成 node_rag + node_reflection 的合并实现：
        # 后续切 StateGraph 时把内部步骤拆出来。
        try:
            underlying_resp = await self._underlying.run(
                query, session_id=session_id, mode="react", intent=intent_ctx
            )
            state.underlying_trace_id = underlying_resp.trace_id
            state.final_answer = underlying_resp.answer
            if underlying_resp.reflection:
                state.reflection_score = underlying_resp.reflection.quality_score
                state.reflection_obj = underlying_resp.reflection
            if underlying_resp.evaluation:
                state.evaluation_passed = underlying_resp.evaluation.passed
                state.evaluation_obj = underlying_resp.evaluation
            # RAG 触发判定：底层评估如果来自 RAG 路径会有特殊 step 标记；
            # 简化：steps 里出现 "rag" 字样就认为走了 rag
            state.rag_used = any(
                "rag" in str(s).lower() for s in (underlying_resp.steps or [])
            )
        except Exception as exc:  # noqa: BLE001
            state.error = state.error or f"node_rag/node_reflection: {exc!s}"

        return self._to_response(state, intent_ctx)

    def invoke(self, query: str, **kwargs: Any) -> AgentResponse:
        """同步包装：跑 asyncio.run；仅供旧代码路径。"""
        return asyncio.run(self.ainvoke(query, **kwargs))

    # ----------------------------------------------------------------
    # 节点实现（暂时合并到底层 run；保留结构便于后续拆真 StateGraph）
    # ----------------------------------------------------------------
    def _node_intent(
        self, state: LangGraphState, intent: IntentContext
    ) -> None:
        """识别 intent 写到 state（可由调用方预填）。"""
        state.intent = intent.intent or "问答"
        state.intent_confidence = intent.confidence

    def _node_rag(self, state: LangGraphState) -> None:
        """占位：rag_used 由 ainvoke 主流程从底层 response.steps 推断填充。"""
        # 真 StateGraph 化后这里会直接调 retriever.retrieve()
        return

    def _node_reflection(self, state: LangGraphState) -> None:
        """占位：reflection_score 由 ainvoke 主流程从 underlying.reflection 提取。"""
        return

    # ----------------------------------------------------------------
    # 转换
    # ----------------------------------------------------------------
    def _to_response(
        self, state: LangGraphState, intent_ctx: IntentContext
    ) -> AgentResponse:
        """图最终状态 → 与 AgentOrchestrator 等价的 AgentResponse。"""
        return AgentResponse(
            answer=state.final_answer,
            mode_used="langgraph",
            success=state.error is None,
            trace_id=state.underlying_trace_id or str(uuid.uuid4()),
            intent=intent_ctx,
            steps=[
                {
                    "step": "langgraph_state",
                    "state_keys": sorted(state.to_state_dict().keys()),
                    "rag_used": state.rag_used,
                    "reflection_score": state.reflection_score,
                    "evaluation_passed": state.evaluation_passed,
                }
            ],
            reflection=state.reflection_obj,
            evaluation=state.evaluation_obj,
            error=state.error,
        )


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------
if __name__ == "__main__":  # pragma: no cover
    from app.core.agent.orchestrator import AgentOrchestrator

    underlying = AgentOrchestrator.__new__(AgentOrchestrator)  # 不解真实 init
    g = LangGraphOrchestrator(underlying)
    print(f"node_order: {g.NODE_ORDER}")
    print(f"state keys: {sorted(LangGraphState().to_state_dict().keys())}")
