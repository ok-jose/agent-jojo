"""HRAgent 单测：业务逻辑 + 端到端 + 引擎复用验证。"""

from __future__ import annotations

import pytest

from app.agents._base.base_agent import (
    BaseBusinessAgent,
)
from app.agents.hr_agent.agent import HRAgent, build_hr_mock_agent
from app.agents.hr_agent.prompt import HR_INTENT_MAP, match_intent
from app.agents.hr_agent.tools import (
    CheckPositionStatusTool,
    EscalateToRecruiterTool,
    GetCandidateDetailTool,
    ScheduleInterviewTool,
    SearchCandidatesTool,
    build_hr_tools,
)
from app.core.tools.registry import ToolRegistry


# ---------------------------------------------------------------------------
# 工具层
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_search_by_skill_hit():
    tool = SearchCandidatesTool()
    out = await tool.execute(skill="Python")
    assert "张明" in out
    assert "6年" in out


@pytest.mark.asyncio
async def test_search_by_skill_with_min_years_filter():
    tool = SearchCandidatesTool()
    out = await tool.execute(skill="前端", min_years=5)
    # c002 是 3 年前端，应被过滤
    assert "李婷" not in out
    assert "未找到" in out or len(out) > 0


@pytest.mark.asyncio
async def test_search_no_skill_returns_error():
    tool = SearchCandidatesTool()
    out = await tool.execute()
    # v0.2.2: 不再硬要求 skill,缺所有关键词时报通用错误,引导 LLM 找岗位要求
    assert "搜索关键词" in out or "skill" in out
    assert "错误" in out


@pytest.mark.asyncio
async def test_candidate_detail_found():
    tool = GetCandidateDetailTool()
    out = await tool.execute(candidate_id="c001")
    assert "张明" in out
    assert "字节跳动" in out
    assert "Kafka" in out


@pytest.mark.asyncio
async def test_candidate_detail_not_found_suggests_search():
    tool = GetCandidateDetailTool()
    out = await tool.execute(candidate_id="c999")
    assert "未找到" in out
    assert "search_candidates" in out


@pytest.mark.asyncio
async def test_schedule_interview_full():
    tool = ScheduleInterviewTool()
    out = await tool.execute(
        candidate_id="c001", position_id="P-2024-001", preferred_time="2026-06-15T14:00"
    )
    assert "IV-" in out
    assert "张明" in out
    assert "P-2024-001" in out


@pytest.mark.asyncio
async def test_schedule_interview_missing_args():
    tool = ScheduleInterviewTool()
    out = await tool.execute(candidate_id="c001")
    assert "不能为空" in out


@pytest.mark.asyncio
async def test_position_status():
    tool = CheckPositionStatusTool()
    out = await tool.execute(position_id="P-2024-001")
    assert "高级后端" in out
    assert "HC: 2" in out


@pytest.mark.asyncio
async def test_escalate_returns_hr_ticket():
    tool = EscalateToRecruiterTool()
    out = await tool.execute(reason="需要谈薪")
    assert "HR-" in out
    assert "谈薪" in out


def test_build_hr_tools_returns_five():
    tools = build_hr_tools()
    assert len(tools) == 5
    names = {t.name for t in tools}
    assert names == {
        "search_candidates",
        "get_candidate_detail",
        "schedule_interview",
        "check_position_status",
        "escalate_to_recruiter",
    }


# ---------------------------------------------------------------------------
# 业务侧：意图匹配
# ---------------------------------------------------------------------------
def test_intent_match_schedule():
    intent = match_intent("帮我约一下 c001 的面试，下周一")
    assert intent.name == "安排面试"
    assert "schedule_interview" in intent.allowed_tools


def test_intent_match_escalate_sensitive_topic():
    intent = match_intent("这个候选人我想谈薪，转 HR 吧")
    assert intent.name == "转招聘 HR"
    assert intent.allowed_tools == ["escalate_to_recruiter"]


def test_intent_match_position_status():
    intent = match_intent("P-2024-001 这个岗位招到几个了？")
    assert intent.name == "查岗位进度"
    assert "check_position_status" in intent.allowed_tools


def test_intent_match_search_candidates():
    intent = match_intent("帮我们组推荐几个 Python 后端")
    assert intent.name == "搜候选人"
    assert "search_candidates" in intent.allowed_tools


def test_intent_match_default():
    intent = match_intent("今天天气真好啊")
    assert intent.name == "其他"
    # Bug #8 fix: 模糊意图不应主动包含 escalate_to_recruiter
    # （业务范围外问题让模型礼貌引导回正题，而不是转人工）
    assert "search_candidates" in intent.allowed_tools
    assert "escalate_to_recruiter" not in intent.allowed_tools


def test_intent_map_covers_all_handled_intents():
    """业务侧必须覆盖至少 4 类核心意图。"""
    intent_names = {name for name, _ in HR_INTENT_MAP}
    assert intent_names >= {
        "安排面试",
        "转招聘 HR",
        "查岗位进度",
        "搜候选人",
    }


# ---------------------------------------------------------------------------
# 引擎集成：复用 base 骨架
# ---------------------------------------------------------------------------
def test_hr_agent_inherits_base_business_agent():
    assert issubclass(HRAgent, BaseBusinessAgent)


def test_hr_agent_registers_all_tools():
    agent = build_hr_mock_agent()
    assert isinstance(agent._registry, ToolRegistry)
    assert len(agent._registry.get_all_tools()) == 5


def test_hr_agent_system_prompt_is_set():
    agent = build_hr_mock_agent()
    assert "小 HR JoJo" in agent.system_prompt


# ---------------------------------------------------------------------------
# 端到端
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_end_to_end_search_candidates():
    scripted = [
        "Thought: 用户要 Python 后端，先搜。\n"
        "Action: search_candidates\n"
        "Action Input: {\"skill\": \"Python\"}\n",
        "Thought: 拿到结果，整理给用户。\n"
        "Final Answer: 找到 1 位匹配的候选人：\n"
        "- [c001] 张明 · 6年 · 字节跳动 · 技能: Python/Go/Kafka/MySQL · 期望 45-60k",
    ]
    agent = build_hr_mock_agent(scripted=scripted)
    resp = await agent.run("帮我们组推荐几个 Python 后端")
    assert resp.success is True
    assert "search_candidates" in resp.tools_used
    assert resp.intent == "搜候选人"
    assert resp.evaluation is not None
    assert resp.evaluation.score > 0


@pytest.mark.asyncio
async def test_end_to_end_schedule_with_full_args():
    scripted = [
        "Thought: 排面试，需要查岗位 + 候选人 + 时间。\n"
        "Action: schedule_interview\n"
        "Action Input: {\"candidate_id\": \"c001\", \"position_id\": \"P-2024-001\", \"preferred_time\": \"2026-06-15T14:00\"}\n",
        "Thought: 拿到回执。\n"
        "Final Answer: 已为 c001 张明 安排面试，面试单 IV-XXX，时间 2026-06-15T14:00。",
    ]
    agent = build_hr_mock_agent(scripted=scripted)
    resp = await agent.run("帮 c001 张明 约一下 P-2024-001 的面试，下周一下午")
    assert resp.success is True
    assert "schedule_interview" in resp.tools_used
    # 业务侧匹配："约一下" 命中"安排面试"
    assert resp.intent == "安排面试"


@pytest.mark.asyncio
async def test_end_to_end_escalate_only():
    scripted = [
        "Thought: 用户要谈薪，直接转 HR。\n"
        "Action: escalate_to_recruiter\n"
        "Action Input: {\"reason\": \"候选人谈薪\"}\n",
        "Thought: 已转。\n"
        "Final Answer: 已转招聘 HR 处理，工单 HR-XXX，1 个工作日内联系。",
    ]
    agent = build_hr_mock_agent(scripted=scripted)
    resp = await agent.run("c001 薪资谈判，转 HR 吧")
    assert resp.success is True
    # 业务侧只允许 escalate_to_recruiter
    assert resp.tools_used == ["escalate_to_recruiter"]


@pytest.mark.asyncio
async def test_end_to_end_position_status():
    scripted = [
        "Thought: 用户问岗位进度。\n"
        "Action: check_position_status\n"
        "Action Input: {\"position_id\": \"P-2024-001\"}\n",
        "Thought: 整理给用户。\n"
        "Final Answer: P-2024-001 高级后端工程师（AI 方向）当前招聘中，HC 2，已面试 8 人，发 1 个 offer。",
    ]
    agent = build_hr_mock_agent(scripted=scripted)
    resp = await agent.run("P-2024-001 这个岗位现在招到几个了？")
    assert resp.success is True
    assert "check_position_status" in resp.tools_used
    assert resp.intent == "查岗位进度"
