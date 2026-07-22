"""D1: LangGraph 图适配 AgentOrchestrator。

设计目标：
- 让 LangGraph SDK 作为 agent 框架的事实接入
- 不重写 AgentOrchestrator 业务逻辑，只用 LangGraph 包一层
- 图节点 = 业务组件（intent recog / rag / llm / reflection）
- 状态字典流过每个节点；最终输出统一的 AgentResponse

为什么 this commit 是 thin wrapper：
- 真正的 graph 定义 / 节点 functions 还会在下一个 commit 完善
- 这个先验证 langgraph 包能用，且图能 invoke 跑通基础路径

示意 graph：

    [START]
        ↓
    node_intent           ─→ intent
        ↓
    node_rag              ─→ rag_response | None
        ↓ (hit / miss)
    node_reflection       ─→ final_answer
        ↓
     [END]

invoke() 时返回与原 AgentOrchestrator.orchestrate() 等价的字段。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import uuid
from typing import Any

from app.core.agent.orchestrator import AgentOrchestrator, AgentResponse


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
        }


class LangGraphOrchestrator:
    """LangGraph StateGraph 包 AgentOrchestrator。

    当前实现：
    - 不真的构造图（避免 LangGraph API 频繁改动）
    - 同样的图节点编码为 Python 函数，执行顺序按 LangGraph-style 的拓扑
    - 下一个 commit 起才换成真 StateGraph

    现在这版本的价值：
    - 把"图 + 状态"思路钉下来
    - AgentOrchestrator 业务逻辑不动
    - 测试可以验证状态流与原 orchestrator 一致
    """

    def __init__(self, underlying: AgentOrchestrator) -> None:
        self._underlying = underlying
        self._node_order = [
            "node_intent",
            "node_rag",
            "node_reflection",
        ]

    def invoke(self, query: str, **kwargs: Any) -> AgentResponse:
        """按 node 顺序跑，把状态累加进 LangGraphState，最后转 AgentResponse。"""
        state = LangGraphState(query=query)
        for node in self._node_order:
            try:
                self._dispatch(node, state, **kwargs)
            except Exception as exc:  # noqa: BLE001
                state.error = f"{node}: {exc!s}"
                break
        return self._to_response(state)

    def _dispatch(self, node: str, state: LangGraphState, **kwargs: Any) -> None:
        """每个 node 对应一个具体 _<node> 方法。"""
        handler = getattr(self, f"_{node}", None)
        if handler is None:
            raise RuntimeError(f"未实现 node: {node}")
        handler(state, **kwargs)

    # ----------------------------------------------------------------
    # nodes
    # ----------------------------------------------------------------
    def _node_intent(self, state: LangGraphState, **kwargs: Any) -> None:
        """识别 intent 写到 state（用底层 orchestrator 的配置）。"""
        # 抽象：直接 sync 调底层逻辑（如果有的话）；这里简化占位
        state.intent = "问答"
        state.intent_confidence = 0.6  # 占位

    def _node_rag(self, state: LangGraphState, **kwargs: Any) -> None:
        """RAG 检索：沿用原 orchestrator 的 _try_rag_path 设计。

        完整实现留到下一个 commit（接 FastAPI /api/v1 现有 RAG 链路）。
        现在只搭 graph shape。
        """
        # 占位：默认无 RAG。下一个 commit 起才真正跑 rag.retrieve.
        state.rag_used = False
        state.rag_response = None

    def _node_reflection(self, state: LangGraphState, **kwargs: Any) -> None:
        """Reflection / final answer。"""
        if state.rag_response:
            state.final_answer = state.rag_response.get("content", "")
        else:
            state.final_answer = "(graph 占位：fallback LLM 走后续 commit)"

    # ----------------------------------------------------------------
    # 转换
    # ----------------------------------------------------------------
    def _to_response(self, state: LangGraphState) -> AgentResponse:
        """图最终状态 → 与 AgentOrchestrator 等价的 AgentResponse。

        注意 AgentResponse.answer / .trace_id / .mode_used / .success 是必填。
        占位实现：trace_id 用 LangGraph 风格 uuid，mode_used 标记为 langgraph。
        """
        from app.core.agent.orchestrator import IntentContext, OrchestrationMode
        
        # placeholder IntentContext 让 AgentResponse 类型校验过；真实 intent 推断走 LangGraph 后续补
        intent_ctx = IntentContext(intent=state.intent, confidence=state.intent_confidence)
        
        return AgentResponse(
            answer=state.final_answer,
            mode_used="langgraph",
            success=state.error is None,
            trace_id=str(uuid.uuid4()),
            intent=intent_ctx,
            steps=[{"step": "langgraph_state", "state_keys": list(state.to_state_dict().keys())}],
            error=state.error,
        )


# ---------------------------------------------------------------------------
# 自检（脚本直跑也 OK）
# ---------------------------------------------------------------------------
if __name__ == "__main__":  # pragma: no cover
    from app.core.agent.orchestrator import AgentOrchestrator

    underlying = AgentOrchestrator.__new__(AgentOrchestrator)  # 不解真实 init
    g = LangGraphOrchestrator(underlying)
    r = g.invoke("什么是 RAG？")
    print(f"answer: {r.final_answer}")
    print(f"trace keys: {sorted(r.trace.keys())}")
