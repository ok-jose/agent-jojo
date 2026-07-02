"""OutputEvaluator 规则化评估器单元测试。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.agent.evaluator import (
    EvaluationReport,
    EvaluatorConfig,
    OutputEvaluator,
    quick_score,
)


@dataclass
class _FakeOutput:
    """兼容 OutputLike 协议的最小数据结构。"""

    success: bool = True
    final_answer: str = ""
    steps: list[Any] = field(default_factory=list)
    error: str | None = None
    degraded: bool = False


def test_perfect_output_scores_high():
    out = _FakeOutput(
        success=True,
        final_answer="这是一个高质量的回答，包含了用户所需的关键信息。",
        steps=[
            {"phase": "react", "raw_llm": "Thought: ...\nAction: x"},
        ],
    )
    report = OutputEvaluator().evaluate(out)
    assert isinstance(report, EvaluationReport)
    assert report.score >= 90
    assert report.passed is True
    assert report.hard_failed is False
    assert report.suggestions == []


def test_empty_answer_is_hard_fail():
    out = _FakeOutput(success=False, final_answer="", error="llm_timeout")
    report = OutputEvaluator().evaluate(out)
    assert report.hard_failed is True
    assert report.passed is False
    # score 反映"其他维度（如 success_flag、fallback_pen）"的扣分，
    # 但 hard_failed=True 已经足以让 passed=False，符合设计意图。
    assert report.score < cfg_default_pass_score()
    assert any(c["id"] == "answer_present" and not c["ok"] for c in report.checks)


def cfg_default_pass_score() -> int:
    return EvaluatorConfig().pass_score


def test_error_phrase_in_answer_is_hard_fail():
    out = _FakeOutput(
        success=True,
        final_answer="抱歉，我无法回答这个问题。",
        steps=[],
    )
    report = OutputEvaluator().evaluate(out)
    assert report.hard_failed is True
    assert any(c["id"] == "no_error_phrase" and not c["ok"] for c in report.checks)


def test_too_long_answer_triggers_check():
    cfg = EvaluatorConfig(max_answer_length=10)
    out = _FakeOutput(final_answer="x" * 200, steps=[])
    report = OutputEvaluator(cfg).evaluate(out)
    assert any(c["id"] == "answer_length" and not c["ok"] for c in report.checks)


def test_step_count_over_threshold():
    cfg = EvaluatorConfig(max_step_count=3)
    out = _FakeOutput(
        final_answer="ok",
        steps=[{"phase": "react"} for _ in range(10)],
    )
    report = OutputEvaluator(cfg).evaluate(out)
    assert any(c["id"] == "step_count_ok" and not c["ok"] for c in report.checks)


def test_parse_failures_in_nested_parsed():
    out = _FakeOutput(
        final_answer="ok",
        steps=[
            {"phase": "react", "parsed": {"parse_error": "bad json"}},
            {"phase": "react", "parsed": {}},
            {"parse_error": "another"},  # 顶层 parse_error
        ],
    )
    report = OutputEvaluator().evaluate(out)
    # 2 处 parse_error
    assert any(c["id"] == "tool_parse_ok" and c["detail"].endswith("2 次") for c in report.checks)


def test_degraded_path_penalizes_score():
    base = _FakeOutput(final_answer="ok", steps=[{"phase": "react"}])
    base_report = OutputEvaluator().evaluate(base)

    degraded = _FakeOutput(
        final_answer="ok", steps=[{"phase": "react"}], degraded=True
    )
    degraded_report = OutputEvaluator().evaluate(degraded)
    assert degraded_report.score < base_report.score


def test_fallback_error_message_is_hard_fail():
    out = _FakeOutput(
        final_answer="ok",
        steps=[],
        error="已达到最大步数限制 (10)，未得到 Final Answer。",
    )
    report = OutputEvaluator().evaluate(out)
    assert report.hard_failed is True
    assert any(c["id"] == "fallback_pen" and not c["ok"] for c in report.checks)


def test_quick_score_helper():
    out = _FakeOutput(final_answer="简短答案")
    score = quick_score(out)
    assert isinstance(score, int)
    assert 0 <= score <= 100


def test_report_to_dict_is_serializable():
    out = _FakeOutput(final_answer="ok", steps=[{"phase": "react"}])
    report = OutputEvaluator().evaluate(out)
    d = report.to_dict()
    assert {"score", "passed", "hard_failed", "checks", "suggestions"} <= d.keys()
    # 全部基础类型，可安全 JSON 序列化
    import json

    json.dumps(d)
