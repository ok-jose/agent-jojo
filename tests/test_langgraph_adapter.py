"""D1: LangGraph 适配器单测 —— graph 拓扑、状态流、占位行为。"""

from __future__ import annotations

import pytest

from app.core.agent.langgraph_adapter import (
    LangGraphOrchestrator,
    LangGraphState,
)
from app.core.agent.orchestrator import AgentOrchestrator


@pytest.fixture
def orchestrator():
    """real AgentOrchestrator 不解实际 init（依赖 LLM/工具注册），用 __new__ 跳 init。"""
    underlying = AgentOrchestrator.__new__(AgentOrchestrator)
    return LangGraphOrchestrator(underlying)


def test_state_to_dict_round_trips_basic_fields():
    s = LangGraphState(
        query="hello",
        intent="问答",
        intent_confidence=0.7,
        rag_used=True,
    )
    d = s.to_state_dict()
    assert d["query"] == "hello"
    assert d["intent"] == "问答"
    assert d["intent_confidence"] == 0.7
    assert d["rag_used"] is True
    assert d["citations"] == []  # 默认值 field


def test_invoke_runs_three_nodes_in_order(orchestrator, monkeypatch):
    """node order：intent → rag → reflection。"""
    seen: list[str] = []

    # 把每个 _node_X 方法包一层装 tracer
    for name in ["intent", "rag", "reflection"]:
        original = getattr(orchestrator, f"_node_{name}")
        def make_recorder(orig, label):
            def wrapped(state, **kw):
                seen.append(label)
                return orig(state, **kw)
            return wrapped
        monkeypatch.setattr(orchestrator, f"_node_{name}", make_recorder(original, name))

    r = orchestrator.invoke("hi")
    assert seen == ["intent", "rag", "reflection"]
    assert r.error is None  # 三个占位节点都不应抛


def test_invoke_records_state_in_trace(orchestrator):
    """AgentResponse.answer 装载 final text；步骤里嵌 LangGraphState。"""
    r = orchestrator.invoke("帮我查一下")
    # final_answer 落到 AgentResponse.answer
    assert r.answer == "(graph 占位：fallback LLM 走后续 commit)"
    # 步骤里记录整状态（AgentResponse.steps）
    assert len(r.steps) >= 1
    step0 = r.steps[0]
    assert step0["step"] == "langgraph_state"
    state_keys = set(step0["state_keys"])
    expected_keys = {
        "query", "intent", "intent_confidence", "rag_used",
        "rag_response", "final_answer", "citations", "error",
    }
    assert expected_keys.issubset(state_keys)
    # mode_used 标记为 langgraph（OrchestrationMode 扩了字面量）
    assert r.mode_used == "langgraph"
    assert r.intent.intent == "问答"
    assert r.intent.confidence == 0.6


def test_invoke_swallows_node_exception_to_error_field(orchestrator, monkeypatch):
    """node 抛错不挂流程，错误写到 state.error。"""
    def boom(state, **kw):
        raise RuntimeError("intentional bomb")
    monkeypatch.setattr(orchestrator, "_node_intent", boom)

    r = orchestrator.invoke("anything")
    assert r.error is not None
    assert "intentional bomb" in r.error
    assert "node_intent" in r.error
    # 后续节点不再跑（被 break）
    assert r.success is False
    assert r.answer == ""  # reflection 没机会写


def test_state_has_independent_defaults():
    """每个 LangGraphState() 实例字段独立（不共享 citations 列表）。"""
    a = LangGraphState()
    b = LangGraphState()
    a.citations.append({"x": 1})
    assert b.citations == []  # dataclass default_factory 保证新 list


def test_citations_field_uses_field_default_factory():
    """dataclass 字段 default_factory=lambda 必须返回新 list（不共享状态）。"""
    s = LangGraphState()
    assert isinstance(s.citations, list)
    assert s.citations == []
