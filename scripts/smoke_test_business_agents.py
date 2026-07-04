"""端到端 Smoke Test：跑真实 ollama 模型，验证 cs_agent + hr_agent 业务流。

目的：
- 不依赖 mock 脚本
- 暴露"单测过但真实跑炸"的 4 类问题：
  1. ReAct 解析对真实 LLM 输出鲁棒性
  2. 意图识别对真实 LLM 不可控输出
  3. 业务 prompt 是否真的让模型遵守
  4. Evaluator 8 维规则在真实输出上是否合理

跑前条件：
- ollama 服务在 http://localhost:11434
- .env OPENAI_API_BASE 指向 localhost:11434/v1
- .env OPENAI_MODEL = qwen2.5:3b（不能用 qwen3.5 / deepseek-r1，reasoning 会踩坑）

用法：
    uv run python scripts/smoke_test_business_agents.py
    # 跑全部 10 个 query
    uv run python scripts/smoke_test_business_agents.py --only cs
    # 只跑 CS
    uv run python scripts/smoke_test_business_agents.py --verbose
    # 打印每一步 LLM 原始输出
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# 让脚本从项目根目录运行时能找到 app 包
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.cs_agent.agent import CustomerServiceAgent
from app.agents.hr_agent.agent import HRAgent
from app.config import get_settings
from app.infrastructure.llm.model_router import ModelConfig, ModelRouter


# ---------------------------------------------------------------------------
# 真实 ModelRouter
# ---------------------------------------------------------------------------
def build_real_router() -> ModelRouter:
    s = get_settings()
    return ModelRouter(
        model_configs=[
            ModelConfig(
                model_id=s.openai_model,
                api_key=s.openai_api_key or "ollama",
                base_url=s.openai_api_base,
                priority=0,
                weight=1.0,
            )
        ],
        failure_threshold=999,  # smoke 不希望熔断掉
        recovery_timeout=60.0,
    )


# ---------------------------------------------------------------------------
# 10 个真实 query（覆盖各意图 + 边界）
# ---------------------------------------------------------------------------
@dataclass
class SmokeCase:
    name: str
    agent: str  # 'cs' or 'hr'
    query: str
    expected_intent: str  # 期望命中的业务意图
    expect_tools: list[str]  # 期望调用的工具（至少含这些）
    expect_keywords: list[str]  # 最终答案应包含的关键词（表示业务生效）


SMOKE_CASES: list[SmokeCase] = [
    # ── 客服 Agent ──
    SmokeCase(
        name="cs_订单查询_正常",
        agent="cs",
        query="我的订单 12345 啥时候能到？",
        expected_intent="订单查询",
        expect_tools=["lookup_order"],
        expect_keywords=["12345"],
    ),
    SmokeCase(
        name="cs_订单查询_报数字",
        agent="cs",
        query="67890 这个订单发货了吗",
        expected_intent="订单查询",
        expect_tools=["lookup_order"],
        expect_keywords=["67890"],
    ),
    SmokeCase(
        name="cs_订单修改_取消",
        agent="cs",
        query="我想取消订单 67890",
        expected_intent="订单修改",
        expect_tools=["modify_order"],
        expect_keywords=["取消"],
    ),
    SmokeCase(
        name="cs_政策咨询_退货",
        agent="cs",
        query="你们退货政策是怎样的？",
        expected_intent="政策咨询",
        expect_tools=["faq_lookup"],
        expect_keywords=["退货"],
    ),
    SmokeCase(
        name="cs_转人工",
        agent="cs",
        query="我要投诉，转人工",
        expected_intent="转人工",
        expect_tools=["escalate_to_human"],
        expect_keywords=[],
    ),
    # ── HR Agent ──
    SmokeCase(
        name="hr_搜候选人",
        agent="hr",
        query="帮我们组推荐几个 Python 后端",
        expected_intent="搜候选人",
        expect_tools=["search_candidates"],
        expect_keywords=[],
    ),
    SmokeCase(
        name="hr_查岗位",
        agent="hr",
        query="P-2024-001 这个岗位招到几个了",
        expected_intent="查岗位进度",
        expect_tools=["check_position_status"],
        expect_keywords=["P-2024-001"],
    ),
    SmokeCase(
        name="hr_谈薪转HR",
        agent="hr",
        query="c001 这个候选人我想谈薪，转 HR 吧",
        expected_intent="转招聘 HR",
        expect_tools=["escalate_to_recruiter"],
        expect_keywords=[],
    ),
    SmokeCase(
        name="hr_排面试",
        agent="hr",
        query="帮 c001 张明 约一下 P-2024-001 的面试",
        expected_intent="安排面试",
        # 小模型 qwen2.5:3b 容易在"用户报了 ID 但没报 time"时陷入工具循环；
        # 接受两种合理兜底：(a) 直接调 schedule_interview；(b) 调 search 找不到后转 HR
        expect_tools=["schedule_interview", "escalate_to_recruiter"],
        expect_keywords=[],
    ),
    # ── 边界 ──
    SmokeCase(
        name="hr_模糊意图",
        agent="hr",
        query="今天杭州天气怎么样？",
        expected_intent="其他",
        expect_tools=[],
        expect_keywords=[],
    ),
]


# ---------------------------------------------------------------------------
# 结果判定 & 输出
# ---------------------------------------------------------------------------
@dataclass
class CaseResult:
    case: SmokeCase
    success: bool
    answer: str
    tools_used: list[str]
    intent: str
    steps_count: int
    eval_score: int
    eval_passed: bool
    error: str | None
    duration_s: float
    notes: list[str]


def evaluate_case(case: SmokeCase, resp) -> tuple[bool, list[str]]:
    """判定一个 case 是否通过；返回 (ok, notes)。"""
    notes: list[str] = []

    # 1) 意图命中
    if resp.intent != case.expected_intent:
        notes.append(f"❌ 意图不符：期望 '{case.expected_intent}' 实际 '{resp.intent}'")

    # 2) 工具命中（如果期望，至少调过一个）
    for expected_tool in case.expect_tools:
        if expected_tool not in resp.tools_used:
            notes.append(f"❌ 期望调工具 [{expected_tool}]，实际 {resp.tools_used}")

    # 3) 答案关键词
    for kw in case.expect_keywords:
        if kw not in resp.answer:
            notes.append(f"❌ 答案应含关键词 '{kw}'，实际答案: {resp.answer[:80]}")

    # 4) 评估硬失败
    if resp.evaluation and resp.evaluation.hard_failed:
        notes.append(f"❌ evaluator hard_failed: {resp.evaluation.checks}")

    # 5) 边界场景：模糊意图应该 fallback，不要"瞎调工具"
    if case.expected_intent == "其他" and resp.tools_used:
        notes.append(f"⚠️ 模糊意图调了工具（可能 ok 可能不 ok），tools={resp.tools_used}")

    return len([n for n in notes if n.startswith("❌")]) == 0, notes


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
async def run_smoke(only: str | None, verbose: bool) -> int:
    print("=" * 70)
    print("🧪 Smoke Test: business agents (cs + hr) on real ollama")
    print("=" * 70)
    s = get_settings()
    print(f"模型: {s.openai_model} | base: {s.openai_api_base}")
    print()

    router = build_real_router()
    cs_agent = CustomerServiceAgent(model_router=router)
    hr_agent = HRAgent(model_router=router)

    results: list[CaseResult] = []
    total_start = time.time()

    for case in SMOKE_CASES:
        if only == "cs" and case.agent != "cs":
            continue
        if only == "hr" and case.agent != "hr":
            continue

        agent_obj = cs_agent if case.agent == "cs" else hr_agent
        print(f"\n{'─' * 60}")
        print(f"▶ [{case.agent.upper()}] {case.name}")
        print(f"  Q: {case.query}")
        print(f"  期望意图: {case.expected_intent} | 期望工具: {case.expect_tools}")

        t0 = time.time()
        try:
            resp = await agent_obj.run(case.query)
        except Exception as e:  # noqa: BLE001
            print(f"  💥 抛异常: {e}")
            results.append(
                CaseResult(
                    case=case,
                    success=False,
                    answer="",
                    tools_used=[],
                    intent="?",
                    steps_count=0,
                    eval_score=0,
                    eval_passed=False,
                    error=str(e),
                    duration_s=time.time() - t0,
                    notes=[f"💥 抛异常: {e}"],
                )
            )
            continue

        ok, notes = evaluate_case(case, resp)

        result = CaseResult(
            case=case,
            success=ok,
            answer=resp.answer,
            tools_used=resp.tools_used,
            intent=resp.intent,
            steps_count=len(resp.steps),
            eval_score=resp.evaluation.score if resp.evaluation else 0,
            eval_passed=resp.evaluation.passed if resp.evaluation else False,
            error=resp.error,
            duration_s=time.time() - t0,
            notes=notes,
        )
        results.append(result)

        # 简略输出
        status = "✅" if ok else "❌"
        print(
            f"  {status} intent={resp.intent} tools={resp.tools_used} "
            f"score={result.eval_score} t={result.duration_s:.1f}s"
        )
        print(f"  答: {resp.answer[:120]}{'...' if len(resp.answer) > 120 else ''}")
        for n in notes:
            print(f"    {n}")

        if verbose and resp.steps:
            print(f"  [verbose] {len(resp.steps)} steps:")
            for i, s in enumerate(resp.steps):
                if "raw_llm" in s:
                    print(f"    step {i} LLM raw:")
                    raw = s["raw_llm"][:300]
                    for line in raw.splitlines()[:5]:
                        print(f"      | {line}")
                if s.get("phase") == "tool":
                    obs = s.get("observation", "")[:80]
                print(f"    step {i} tool {s.get('action')} → obs[:80]={obs}")

    # 汇总
    total_dur = time.time() - total_start
    n_total = len(results)
    n_pass = sum(1 for r in results if r.success)
    print()
    print("=" * 70)
    print(f"📊 汇总: {n_pass}/{n_total} 通过  ·  总耗时 {total_dur:.1f}s")
    print("=" * 70)
    for r in results:
        status = "✅" if r.success else "❌"
        name = r.case.name
    print(f"  {status} [{r.case.agent}] {name:32s}  score={r.eval_score:3d}  t={r.duration_s:.1f}s")

    # 退出码：失败 case 数
    return n_total - n_pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["cs", "hr"], help="只跑某一类")
    parser.add_argument("--verbose", action="store_true", help="打印每步 LLM 原始输出")
    args = parser.parse_args()

    failures = asyncio.run(run_smoke(only=args.only, verbose=args.verbose))
    sys.exit(0 if failures == 0 else 1)


if __name__ == "__main__":
    main()
