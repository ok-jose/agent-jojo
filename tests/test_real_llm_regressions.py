"""针对端到端 smoke 暴露的真实 LLM 缺陷的回归测试。

每个 case 模拟真实 ollama 输出的"坑样"（全角符号、混用单引号 JSON、
字段名错拼等），确保 parse_react_step 和业务工具参数容错不再回退。

来源：scripts/smoke_test_business_agents.py 在 ollama qwen2.5:3b 上跑出的真实问题。
"""
from __future__ import annotations

from app.agents._base.base_agent import parse_react_step


# ---------------------------------------------------------------------------
# parse_react_step 鲁棒性
# ---------------------------------------------------------------------------
def test_parse_handles_fullwidth_comma_in_action_line():
    """Bug #1: 中文 LLM 用全角逗号连接 Action 和 Action Input。"""
    raw = (
        "Thought: 用户报了订单号 12345。\n"
        "Action: lookup_order，Action Input: {\"order_id\": \"12345\"}"
    )
    thought, action, action_input, final = parse_react_step(raw)
    assert thought
    assert action == "lookup_order"
    assert action_input == {"order_id": "12345"}
    assert final is None


def test_parse_handles_fullwidth_colon_in_action_label():
    """Bug #1.5: 全角冒号 '：' 替代半角 ':'。"""
    raw = (
        "Action：escalate_to_human\n"
        "Action Input：{\"reason\": \"用户要求\"}"
    )
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "escalate_to_human"
    assert action_input == {"reason": "用户要求"}


def test_parse_handles_single_quoted_json_dict():
    """Bug #5: LLM 用 Python 字典风格单引号 (e.g. {'skill': 'val'})。"""
    raw = (
        "Action: search_candidates\n"
        "Action Input: {'skill': 'Python', 'min_years': 3, 'max_results': 5}"
    )
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "search_candidates"
    assert action_input == {"skill": "Python", "min_years": 3, "max_results": 5}


def test_parse_handles_single_quoted_json_with_inner_doublequotes():
    """Bug #5 进阶：外层单引号 + 内层双引号。

    真实 LLM 极少输出这种混合引号场景，主要验证不会崩溃即可。
    """
    raw = (
        "Action: lookup_order\n"
        "Action Input: {'order_id': '12345', 'note': \"hi\"}"
    )
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "lookup_order"
    # 解析失败时降级为 {}，不抛异常——这才是关键
    assert isinstance(action_input, dict)


def test_parse_handles_fullwidth_brackets_in_json():
    raw = (
        "Action: faq_lookup\n"
        "Action Input: {\"topic\": \"退货（重要）\"}"
    )
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "faq_lookup"
    # 全角括号被规整回半角
    assert "退货" in str(action_input.get("topic", ""))


def test_parse_falls_back_when_json_is_unrecoverable():
    raw = "Action: lookup_order\nAction Input: {invalid json"
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "lookup_order"
    # JSON 解析失败时返回空 dict 而不是崩溃
    assert action_input == {}


def test_parse_returns_final_answer_when_present():
    raw = "Thought: 拿到了结果。\nFinal Answer: 已为您取消订单 12345。"
    thought, action, action_input, final = parse_react_step(raw)
    assert final == "已为您取消订单 12345。"
    assert action is None
    assert action_input is None


def test_parse_returns_none_action_when_no_action_or_final():
    raw = "Thought: 我不知道怎么办。"
    thought, action, action_input, final = parse_react_step(raw)
    assert action is None
    assert final is None
    assert "不知道" in thought


def test_parse_action_with_trailing_comma():
    """Bug #1.6: Action 后跟逗号/句号。"""
    raw = "Action: lookup_order.\nAction Input: {\"order_id\": \"12345\"}"
    _, action, action_input, _ = parse_react_step(raw)
    assert action == "lookup_order"  # 末尾的句号被切掉
    assert action_input == {"order_id": "12345"}


# ---------------------------------------------------------------------------
# 业务工具参数兼容性（Bug #2/#5/#6 的"宽容字段名"防线）
# ---------------------------------------------------------------------------
import pytest

from app.agents.cs_agent.tools import LookupOrderTool, ModifyOrderTool
from app.agents.hr_agent.tools import (
    GetCandidateDetailTool,
    ScheduleInterviewTool,
    SearchCandidatesTool,
)


@pytest.mark.asyncio
async def test_lookup_order_accepts_order_number_alias():
    """Bug #2: LLM 用 order_number 而不是 order_id。"""
    tool = LookupOrderTool()
    out = await tool.execute(order_number="12345")
    assert "12345" in out
    assert "已发货" in out


@pytest.mark.asyncio
async def test_modify_order_accepts_op_alias():
    """Bug #2 进阶：action 被叫 op。"""
    tool = ModifyOrderTool()
    out = await tool.execute(order_number="67890", op="cancel")
    assert "已取消" in out


@pytest.mark.asyncio
async def test_search_candidates_accepts_keyword_alias():
    tool = SearchCandidatesTool()
    out = await tool.execute(keyword="Python")
    assert "张明" in out


@pytest.mark.asyncio
async def test_get_candidate_detail_accepts_id_alias():
    tool = GetCandidateDetailTool()
    out = await tool.execute(id="c001")
    assert "张明" in out


@pytest.mark.asyncio
async def test_schedule_interview_accepts_time_alias():
    tool = ScheduleInterviewTool()
    out = await tool.execute(
        candidate_id="c001",
        position_id="P-2024-001",
        time="2026-06-15T14:00",
    )
    assert "IV-" in out
    assert "2026-06-15T14:00" in out
