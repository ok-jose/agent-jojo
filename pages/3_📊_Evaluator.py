"""Streamlit 页面：OutputEvaluator 调试器。

用途：
- 不依赖后端 API，独立构造 mock AgentResponse，看 evaluator 怎么打分
- 调整阈值（pass_score / max_answer_length / max_step_count），观察分数变化
- 调单个输入（答案内容、步骤数、降级标志）看对各维度的影响
- 给一份可分享的"对照表"——拿这个页给面试官演示很直观
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import streamlit as st

from app.config import EvaluatorSettings, Settings, get_settings
from app.core.agent.evaluator import OutputEvaluator

st.set_page_config(
    page_title="Evaluator 调试器",
    page_icon="📊",
    layout="wide",
)
st.title("📊 OutputEvaluator 调试器")
st.caption(
    "不依赖后端 API：构造 mock AgentResponse → 调 OutputEvaluator → "
    "可视化各维度得分与硬失败触发。"
)


# ---------------------------------------------------------------------------
# Mock AgentResponse
# ---------------------------------------------------------------------------
@dataclass
class _MockOutput:
    success: bool
    final_answer: str
    steps: list[Any] = field(default_factory=list)
    error: str | None = None
    degraded: bool = False


# ---------------------------------------------------------------------------
# 阈值侧边栏
# ---------------------------------------------------------------------------
settings: Settings = get_settings()
default_es: EvaluatorSettings = settings.evaluator

with st.sidebar:
    st.header("⚙️ 阈值（实时生效）")
    st.caption("修改即时重算；不写 .env 不会持久。")

    enabled = st.toggle("启用 Evaluator", value=default_es.enabled)
    pass_score = st.slider("pass_score", 0, 100, default_es.pass_score)
    min_answer_length = st.number_input(
        "min_answer_length", 0, 100, default_es.min_answer_length
    )
    max_answer_length = st.number_input(
        "max_answer_length", 100, 50000, default_es.max_answer_length, step=100
    )
    max_step_count = st.number_input(
        "max_step_count", 1, 200, default_es.max_step_count
    )

    st.divider()
    st.caption("📌 来自 settings.evaluator 当前实际值：")
    st.code(
        f"pass_score={default_es.pass_score}\n"
        f"min_answer_length={default_es.min_answer_length}\n"
        f"max_answer_length={default_es.max_answer_length}\n"
        f"max_step_count={default_es.max_step_count}\n"
        f"enabled={default_es.enabled}",
        language="yaml",
    )

# 用侧边栏实时值构造 EvaluatorConfig
eval_cfg = type(default_es)(
    enabled=enabled,
    pass_score=pass_score,
    min_answer_length=min_answer_length,
    max_answer_length=max_answer_length,
    max_step_count=max_step_count,
    # 剩下字段用默认
)
evaluator = OutputEvaluator(eval_cfg)


# ---------------------------------------------------------------------------
# 输入区
# ---------------------------------------------------------------------------
st.subheader("1️⃣ 构造一个 Mock AgentResponse")

preset_col, _ = st.columns([1, 4])
with preset_col:
    preset = st.selectbox(
        "快捷预设",
        options=[
            "（自定义）",
            "✅ 完美答案",
            "❌ 空答案",
            "❌ 'I don't know'",
            "⚠️ 触发降级",
            "⚠️ 工具解析失败 2 次",
            "❌ 步骤数过多",
        ],
    )

preset_map = {
    "✅ 完美答案": _MockOutput(
        success=True,
        final_answer="FastAPI 是一个基于 Python 的现代 Web 框架，性能优秀，类型提示完善。",
        steps=[
            {"phase": "react", "parsed": {"action": "search", "action_input": {"q": "FastAPI"}}},
        ],
    ),
    "❌ 空答案": _MockOutput(success=False, final_answer="", error="llm_timeout"),
    "❌ 'I don't know'": _MockOutput(
        success=True,
        final_answer="抱歉，我无法回答这个问题。",
        steps=[],
    ),
    "⚠️ 触发降级": _MockOutput(
        success=True,
        final_answer="降级到 ReAct 后得到的答案，逻辑通顺。",
        steps=[{"phase": "react"}],
        degraded=True,
    ),
    "⚠️ 工具解析失败 2 次": _MockOutput(
        success=True,
        final_answer="虽然工具解析有问题，但最终还是拼出了答案。",
        steps=[
            {"phase": "react", "parsed": {"parse_error": "Action Input 不是合法 JSON"}},
            {"phase": "react", "parsed": {"parse_error": "无法解析 Action Input"}},
            {"phase": "react", "parsed": {"action": "ok"}},
        ],
    ),
    "❌ 步骤数过多": _MockOutput(
        success=True,
        final_answer="ok",
        steps=[{"phase": "react"} for _ in range(50)],
    ),
}

if preset != "（自定义）":
    mock = preset_map[preset]
    answer_input = mock.final_answer
    success_input = mock.success
    degraded_input = mock.degraded
    error_input = mock.error or ""
    step_count_input = len(mock.steps)
    parse_error_count = sum(
        1
        for s in mock.steps
        if (isinstance(s, dict) and (
            "parse_error" in s
            or (isinstance(s.get("parsed"), dict) and "parse_error" in s["parsed"])
        ))
    )
else:
    answer_input = ""
    success_input = True
    degraded_input = False
    error_input = ""
    step_count_input = 0
    parse_error_count = 0

c1, c2 = st.columns(2)
with c1:
    answer = st.text_area("final_answer", value=answer_input, height=120)
    success = st.checkbox("success", value=success_input)
    degraded = st.checkbox("degraded（触发 plan→react 降级）", value=degraded_input)
with c2:
    error_msg = st.text_input("error", value=error_input)
    step_count = st.number_input("步骤数", 0, 200, step_count_input)
    parse_errs = st.number_input("其中 parse_error 次数", 0, 200, parse_error_count)

# 构造 mock steps 列表（只填最简结构供 evaluator 检查）
mock_steps: list[dict[str, Any]] = []
for i in range(int(step_count)):
    rec: dict[str, Any] = {"phase": "react", "step": i}
    if i < int(parse_errs):
        rec["parsed"] = {"parse_error": "bad json"}
    mock_steps.append(rec)

mock = _MockOutput(
    success=bool(success),
    final_answer=answer,
    steps=mock_steps,
    error=error_msg or None,
    degraded=bool(degraded),
)


# ---------------------------------------------------------------------------
# 评估 + 可视化
# ---------------------------------------------------------------------------
st.subheader("2️⃣ 评估结果")

if not enabled:
    st.info("⚠️ Evaluator 已禁用，启用后可看分。")
    st.stop()

report = evaluator.evaluate(mock)

# 顶部 4 个 metric
m1, m2, m3, m4 = st.columns(4)
m1.metric("Score", f"{report.score} / 100", delta=None)
m2.metric(
    "Passed",
    "✅ 是" if report.passed else "❌ 否",
    delta=f"阈值 {pass_score}",
    delta_color="off",
)
m3.metric(
    "Hard Failed",
    "🔴 是" if report.hard_failed else "🟢 否",
    delta=None,
)
m4.metric(
    "检查项",
    f"{sum(1 for c in report.checks if c['ok'])}/{len(report.checks)}",
    delta=None,
)

# 进度条
st.progress(report.score / 100, text=f"综合分 {report.score} / 100")

# 逐项检查
st.subheader("3️⃣ 各维度检查明细")
for c in report.checks:
    icon = "✅" if c["ok"] else "❌"
    weight_str = f"{c['weight']:+d}"
    st.markdown(
        f"{icon} **{c['id']}** · 权重 `{weight_str}`  \n"
        f"　　{c['detail']}"
    )

# 改进建议
if report.suggestions:
    st.subheader("4️⃣ 改进建议")
    for s in report.suggestions:
        st.markdown(f"- 💡 {s}")
else:
    st.subheader("4️⃣ 改进建议")
    st.caption("（无）")

# 原始 JSON
with st.expander("🔍 原始 EvaluationReport (JSON)"):
    import json

    st.code(json.dumps(report.to_dict(), indent=2, ensure_ascii=False), language="json")

# 8 维图（用简易条形图）
st.subheader("5️⃣ 8 维权重分布（参考）")
weights = [
    ("answer_present", 25, "答案非空"),
    ("answer_length", 10, "长度合理"),
    ("no_error_phrase", 20, "无失败信号"),
    ("step_count_ok", 10, "步骤数正常"),
    ("tool_parse_ok", 15, "工具解析 OK"),
    ("success_flag", 10, "success=True"),
    ("degradation_pen", -10, "降级惩罚"),
    ("fallback_pen", -25, "fallback 惩罚"),
]
for cid, w, desc in weights:
    bar_pct = max(0, min(100, (w + 25) * 2))  # 映射 [-25, 25] → [0, 100]
    st.markdown(f"**{cid}** ({desc}) — 权重 `{w:+d}`")
    st.progress(bar_pct / 100)


# ---------------------------------------------------------------------------
# 批量对比：一次跑 6 个预设，看分数分布
# ---------------------------------------------------------------------------
st.divider()
st.subheader("6️⃣ 批量对比（用当前阈值跑所有预设）")

batch_results: list[dict[str, Any]] = []
for name, mock_in in preset_map.items():
    r = evaluator.evaluate(mock_in)
    batch_results.append(
        {
            "preset": name,
            "score": r.score,
            "passed": r.passed,
            "hard_failed": r.hard_failed,
        }
    )

st.dataframe(
    batch_results,
    column_config={
        "preset": "预设",
        "score": st.column_config.ProgressColumn(
            "分数", min_value=0, max_value=100, format="%d"
        ),
        "passed": st.column_config.CheckboxColumn("通过"),
        "hard_failed": st.column_config.CheckboxColumn("硬失败"),
    },
    use_container_width=True,
    hide_index=True,
)
