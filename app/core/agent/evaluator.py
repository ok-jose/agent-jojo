"""
Output Evaluator：基于规则的输出质量与策略评估。

设计定位：
- 反思（reflection.py）调用 LLM 做"语义级"评估；
- 本模块用纯规则做"快路径"评估：空答案、超长、降级触发、步骤数异常、动作解析失败等。
- Evaluator 在 orchestrator 中可作为 reflection 之前的轻量 gate，避免对明显低质量输出做 LLM 评估。

可作为：
- CI 红线：单元测试或测试脚本调用，对 AgentResponse 打分；
- 在线质量监控：每次 Agent 响应附带 EvaluationReport；
- A/B 评估：同一 query 多次运行，对比 evaluator 打分分布。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 配置 & 协议
# ---------------------------------------------------------------------------
@dataclass
class EvaluatorConfig:
    """Evaluator 阈值配置。"""

    min_answer_length: int = 1
    """最小答案字符数；过短视为低质量（除非业务允许"无答案"）。"""

    max_answer_length: int = 8000
    """超过此长度视为可疑超长（可能失控重试或循环粘贴）。"""

    max_step_count: int = 30
    """单次执行步骤数上限。"""

    error_phrases: tuple[str, ...] = (
        "我不知道",
        "I don't know",
        "抱歉，我无法",
        "I'm sorry, I can't",
        "未得到 Final Answer",
        "已达到最大步数",
    )
    """出现这些短语视为显式失败信号。"""

    fallback_failure_score: int = 40
    """触发降级（plan→react）时的兜底分。"""

    degraded_score: int = 70
    """发生降级但仍成功时的减分。"""

    pass_score: int = 70
    """≥ pass_score 视为通过。"""


class OutputLike(Protocol):
    """可评估的输出协议：兼容 AgentResponse / AgentResult。"""

    success: bool
    final_answer: str
    steps: Sequence[Any]
    error: str | None
    degraded: bool


# ---------------------------------------------------------------------------
# 报告结构
# ---------------------------------------------------------------------------
@dataclass
class EvaluationReport:
    """Evaluator 输出报告。"""

    score: int
    """综合质量分（0~100）。"""

    passed: bool
    """是否通过 pass_score 阈值。"""

    hard_failed: bool
    """硬性失败（如空答案/降级失败/解析异常），即使 score 不低也算 hard fail。"""

    checks: list[dict[str, Any]] = field(default_factory=list)
    """逐项检查明细。"""

    suggestions: list[str] = field(default_factory=list)
    """改进建议（给上层调用者）。"""

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "passed": self.passed,
            "hard_failed": self.hard_failed,
            "checks": list(self.checks),
            "suggestions": list(self.suggestions),
        }


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
_ERROR_PHRASE_RE = re.compile("|".join(re.escape(p) for p in EvaluatorConfig().error_phrases), re.I)


def _truncate(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    return s[:n] + f"...(共 {len(s)} 字符)"


def _check(check_id: str, ok: bool, detail: str, weight: int) -> dict[str, Any]:
    return {"id": check_id, "ok": ok, "weight": weight, "detail": detail}


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------
class OutputEvaluator:
    """
    规则化输出评估器。

    用法：
        evaluator = OutputEvaluator()
        report = evaluator.evaluate(agent_response)

    评估维度（每项带权重，最终归一化到 0~100）：
        - answer_present    ：答案非空且达到最小长度（权重 25）
        - answer_length     ：答案长度在合理区间（权重 10）
        - no_error_phrase   ：答案内未出现"我不知道/未得到 Final Answer"等失败信号（权重 20）
        - step_count_ok     ：步骤数未超阈值（权重 10）
        - tool_parse_ok     ：步骤中 Action Input 解析失败次数（权重 15）
        - success_flag      ：success=True（权重 10）
        - degradation_pen   ：degraded=True 减分（权重 -10）
        - fallback_pen      ：error_msg 触发 fallback failure（权重 -25）
    """

    def __init__(self, config: EvaluatorConfig | None = None) -> None:
        self.config = config or EvaluatorConfig()

    def evaluate(self, output: OutputLike) -> EvaluationReport:
        cfg = self.config
        checks: list[dict[str, Any]] = []
        suggestions: list[str] = []
        raw_score = 0
        hard_failed = False

        answer = (output.final_answer or "").strip()

        # 1) 答案非空 + 最小长度
        if not answer:
            checks.append(_check("answer_present", False, "答案为空", 25))
            hard_failed = True
            suggestions.append("检查上游 LLM 是否超时/被熔断；确认 prompt 是否完整。")
        elif len(answer) < cfg.min_answer_length:
            checks.append(
                _check("answer_present", False, f"答案过短（{len(answer)} 字符）", 25)
            )
            suggestions.append("可能是截断；考虑增大 max_tokens 或检查 finish_reason。")
        else:
            checks.append(_check("answer_present", True, f"答案长度 {len(answer)} 字符", 25))
            raw_score += 25

        # 2) 答案长度在合理区间
        if len(answer) > cfg.max_answer_length:
            checks.append(
                _check(
                    "answer_length",
                    False,
                    f"答案过长（{len(answer)} 字符 > {cfg.max_answer_length}）",
                    10,
                )
            )
            suggestions.append("答案可能失控；检查是否陷入重试循环或拼接了多次工具返回。")
        else:
            checks.append(_check("answer_length", True, "答案长度在合理区间", 10))
            raw_score += 10

        # 3) 答案中不包含失败信号短语
        if answer and _ERROR_PHRASE_RE.search(answer):
            checks.append(
                _check(
                    "no_error_phrase",
                    False,
                    "答案中检测到显式失败信号（I don't know / 未得到 Final Answer 等）",
                    20,
                )
            )
            hard_failed = True
            suggestions.append("模型对问题缺乏把握；检查 RAG 检索质量或工具是否可用。")
        else:
            checks.append(_check("no_error_phrase", True, "未检测到失败信号短语", 20))
            raw_score += 20

        # 4) 步骤数
        step_count = len(output.steps or [])
        if step_count > cfg.max_step_count:
            checks.append(
                _check(
                    "step_count_ok",
                    False,
                    f"步骤数过多（{step_count} > {cfg.max_step_count}）",
                    10,
                )
            )
            suggestions.append("可能存在死循环；降低 max_steps 或收紧工具列表。")
        else:
            checks.append(_check("step_count_ok", True, f"步骤数 {step_count}", 10))
            raw_score += 10

        # 5) Action Input 解析失败次数
        parse_failures = self._count_parse_failures(output.steps or [])
        if parse_failures > 0:
            checks.append(
                _check(
                    "tool_parse_ok",
                    False,
                    f"工具参数解析失败 {parse_failures} 次",
                    15,
                )
            )
            suggestions.append("模型输出格式不稳定；考虑加入 JSON 修复或显式 few-shot。")
        else:
            checks.append(_check("tool_parse_ok", True, "工具参数解析全部成功", 15))
            raw_score += 15

        # 6) success 标志
        if not output.success:
            checks.append(_check("success_flag", False, "success=False", 10))
            hard_failed = True
        else:
            checks.append(_check("success_flag", True, "success=True", 10))
            raw_score += 10

        # 7) 降级惩罚
        if getattr(output, "degraded", False):
            checks.append(
                _check(
                    "degradation_pen",
                    False,
                    "触发了 plan_execute→react 降级",
                    -10,
                )
            )
            raw_score -= 10
            suggestions.append("Planner 阶段失败；检查 planner prompt 或工具可用性。")
        else:
            checks.append(_check("degradation_pen", True, "未触发降级", 0))

        # 8) Fallback failure（error_msg 包含 fallback 信号）
        err = (output.error or "").lower()
        if err and any(p.lower() in err for p in ("fallback", "已达到最大步数", "未得到 final answer")):
            checks.append(
                _check(
                    "fallback_pen",
                    False,
                    f"检测到 fallback 失败信号: {err[:80]}",
                    -25,
                )
            )
            raw_score -= 25
            hard_failed = True
        else:
            checks.append(_check("fallback_pen", True, "无 fallback 失败信号", 0))

        score = max(0, min(100, raw_score))
        passed = score >= cfg.pass_score and not hard_failed

        return EvaluationReport(
            score=score,
            passed=passed,
            hard_failed=hard_failed,
            checks=checks,
            suggestions=suggestions,
        )

    @staticmethod
    def _count_parse_failures(steps: Sequence[Any]) -> int:
        """统计步骤中包含 'parse_error' 的次数。"""
        cnt = 0
        for s in steps:
            if isinstance(s, dict):
                if "parse_error" in s:
                    cnt += 1
                # 兼容嵌套：{'parsed': {'parse_error': ...}}
                parsed = s.get("parsed")
                if isinstance(parsed, dict) and "parse_error" in parsed:
                    cnt += 1
            else:
                p = getattr(s, "parsed", None)
                if isinstance(p, dict) and "parse_error" in p:
                    cnt += 1
        return cnt


# ---------------------------------------------------------------------------
# 便捷函数（无状态、便于单测）
# ---------------------------------------------------------------------------
def quick_score(output: OutputLike, config: EvaluatorConfig | None = None) -> int:
    """仅返回分数（0~100）。"""
    return OutputEvaluator(config).evaluate(output).score
