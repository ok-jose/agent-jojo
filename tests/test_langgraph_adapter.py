"""D1 step 2: LangGraph 适配器单测 —— 真 delegate 到 AgentOrchestrator.run。

旧版（D1 step 1）是 stub 占位测试；新版测：
- ainvoke 真打底层
- 返回的 AgentResponse 标记 mode_used="langgraph"
- 错误路径优雅降级到 state.error
- sync invoke() 走 asyncio.run 调 ainvoke()
- state 结构字段独立默认
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.agent.langgraph_adapter import (
    LangGraphOrchestrator,
    LangGraphState,
)
from app.core.agent.orchestrator import (
    AgentOrchestrator,
    AgentResponse,
    IntentContext,
    ReflectionReport,
    EvaluationReport,
)


@pytest.fixture
def fake_underlying():
    """假的 AgentOrchestrator：构造时不连 LLM，run() 返回受控 AgentResponse。

    用 __new__ 跳 init；手动挂一个 async def run() 作 fake。
    """
    u = AgentOrchestrator.__new__(AgentOrchestrator)
    _u = u  # 闭包捕获用

    async def fake_run(
        user_input: str,
        session_id: str = "default",
        mode: str = "react",
        intent: IntentContext | None = None,
        **kw: Any,
    ) -> AgentResponse:
        # 闭包捕获 u（fixture 函数本身不能访问属性，要拿返回值）
        _u.last_call = {
            "user_input": user_input,
            "session_id": session_id,
            "mode": mode,
            "intent": intent,
        }
        if _u.next_error:
            err = _u.next_error
            _u.next_error = None
            raise err
        return AgentResponse(
            answer=f"[underlying:{mode}] {user_input}",
            mode_used=mode,
            success=True,
            trace_id=_u.next_trace_id,
            intent=intent or IntentContext(intent="问答", confidence=0.5),
            steps=_u.next_steps,
            reflection=_u.next_reflection,
            evaluation=_u.next_evaluation,
        )

    u.run = fake_run  # type: ignore[method-assign]
    u.last_call = {}  # type: ignore[attr-defined]
    u.next_error: Exception | None = None  # type: ignore[attr-defined]
    u.next_trace_id = "trace-fake-001"  # type: ignore[attr-defined]
    u.next_steps: list[dict[str, Any]] = [{"phase": "react.step", "i": 1}]  # type: ignore[attr-defined]
    u.next_reflection: ReflectionReport | None = None  # type: ignore[attr-defined]
    u.next_evaluation: EvaluationReport | None = None  # type: ignore[attr-defined]
    return u


@pytest.fixture
def orchestrator(fake_underlying):
    return LangGraphOrchestrator(fake_underlying)


# ───────────────────────── LangGraphState ─────────────────────────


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
    assert d["citations"] == []


def test_state_has_independent_defaults():
    s1 = LangGraphState()
    s2 = LangGraphState()
    s1.citations.append({"x": 1})
    assert s2.citations == []  # dataclass field(default_factory=...) 隔离


def test_state_dict_keys_includes_step2_fields():
    d = LangGraphState().to_state_dict()
    assert {"underlying_trace_id", "reflection_score", "evaluation_passed"} <= set(d)


# ───────────────────────── ainvoke（主路径） ─────────────────────────


@pytest.mark.asyncio
async def test_ainvoke_delegates_to_underlying_run(orchestrator, fake_underlying):
    resp = await orchestrator.ainvoke("什么是 RAG？", session_id="s-1")
    # 确认有打到 fake_underlying.run
    assert fake_underlying.last_call["user_input"] == "什么是 RAG？"
    assert fake_underlying.last_call["session_id"] == "s-1"
    assert fake_underlying.last_call["mode"] == "react"
    # 返回值字段
    assert resp.answer == "[underlying:react] 什么是 RAG？"
    assert resp.mode_used == "langgraph"  # ← 关键：覆写成 langgraph 标记
    assert resp.success is True
    assert resp.trace_id == "trace-fake-001"  # 来自底层


@pytest.mark.asyncio
async def test_ainvoke_preserves_underlying_trace_id(orchestrator, fake_underlying):
    fake_underlying.next_trace_id = "trace-step2-xyz"
    resp = await orchestrator.ainvoke("test")
    assert resp.trace_id == "trace-step2-xyz"


@pytest.mark.asyncio
async def test_ainvoke_captures_reflection_score(orchestrator, fake_underlying):
    fake_underlying.next_reflection = ReflectionReport(
        quality_score=88,
        is_complete=True,
        likely_hallucination=False,
        hallucination_reasons=[],
        completeness_notes="ok",
        suggestions=["可加引用"],
        summary="测试用反射报告",
    )
    resp = await orchestrator.ainvoke("test")
    assert resp.reflection is not None
    assert resp.reflection.quality_score == 88


@pytest.mark.asyncio
async def test_ainvoke_captures_evaluation_passed(orchestrator, fake_underlying):
    fake_underlying.next_evaluation = EvaluationReport(
        score=80, passed=True, hard_failed=False, checks=[], suggestions=[]
    )
    resp = await orchestrator.ainvoke("test")
    assert resp.evaluation is not None
    assert resp.evaluation.passed is True


@pytest.mark.asyncio
async def test_ainvoke_catches_underlying_exception(orchestrator, fake_underlying):
    fake_underlying.next_error = RuntimeError("model timeout")
    resp = await orchestrator.ainvoke("test")
    assert resp.success is False
    assert resp.error is not None
    assert "model timeout" in resp.error


@pytest.mark.asyncio
async def test_ainvoke_includes_state_summary_in_steps(orchestrator):
    resp = await orchestrator.ainvoke("hi")
    assert len(resp.steps) >= 1
    step0 = resp.steps[0]
    assert step0["step"] == "langgraph_state"
    assert "rag_used" in step0
    assert "reflection_score" in step0
    assert "evaluation_passed" in step0


@pytest.mark.asyncio
async def test_ainvoke_intent_overrides_default(orchestrator, fake_underlying):
    intent_ctx = IntentContext(intent="HR招聘", confidence=0.9, slots={"role": "前端"})
    await orchestrator.ainvoke("找人", intent=intent_ctx)
    assert fake_underlying.last_call["intent"] is intent_ctx


# ───────────────────────── invoke（同步包装） ─────────────────────────


def test_invoke_sync_runs_ainvoke(orchestrator):
    """sync invoke() 应该走 asyncio.run 调 ainvoke()。"""
    r = orchestrator.invoke("sync-test")
    assert r.mode_used == "langgraph"
    assert "sync-test" in r.answer


def test_invoke_sync_propagates_error(orchestrator, fake_underlying):
    fake_underlying.next_error = ValueError("boom")
    r = orchestrator.invoke("test")
    assert r.success is False
    assert "boom" in r.error


# ───────────────────────── node order 常量 ─────────────────────────


def test_node_order_is_frozen():
    assert LangGraphOrchestrator.NODE_ORDER == ("node_intent", "node_rag", "node_reflection")
