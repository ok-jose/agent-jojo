"""CustomerServiceAgent 单测：业务逻辑 + 引擎调用验证。"""

from __future__ import annotations

import pytest

from app.agents.cs_agent.agent import build_mock_agent
from app.agents.cs_agent.prompt import CS_INTENT_MAP, match_intent
from app.agents.cs_agent.tools import (
    EscalateTool,
    FAQTool,
    LookupOrderTool,
    ModifyOrderTool,
    build_cs_tools,
)
from app.core.tools.registry import ToolRegistry


# ---------------------------------------------------------------------------
# 工具层
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_lookup_order_found():
    tool = LookupOrderTool()
    out = await tool.execute(order_id="12345")
    assert "12345" in out
    assert "已发货" in out
    assert "顺丰" in out


@pytest.mark.asyncio
async def test_lookup_order_not_found():
    tool = LookupOrderTool()
    out = await tool.execute(order_id="00000")
    assert "未找到" in out


@pytest.mark.asyncio
async def test_modify_cancel_unpaid_order():
    tool = ModifyOrderTool()
    out = await tool.execute(order_id="67890", action="cancel")
    assert "已取消" in out


@pytest.mark.asyncio
async def test_modify_cancel_shipped_blocked():
    tool = ModifyOrderTool()
    out = await tool.execute(order_id="12345", action="cancel")
    assert "已发货" in out
    assert "无法直接取消" in out


@pytest.mark.asyncio
async def test_faq_lookup_hit():
    tool = FAQTool()
    out = await tool.execute(topic="退货")
    assert "7 天无理由退货" in out


@pytest.mark.asyncio
async def test_faq_lookup_miss_lists_topics():
    tool = FAQTool()
    out = await tool.execute(topic="颜色")
    assert "未匹配" in out
    assert "退货" in out  # 兜底列出 topic


@pytest.mark.asyncio
async def test_escalate_returns_ticket_id():
    tool = EscalateTool()
    out = await tool.execute(reason="用户要求转人工")
    assert "TCK-" in out
    assert "用户要求转人工" in out


def test_build_cs_tools_returns_four():
    tools = build_cs_tools()
    assert len(tools) == 4
    names = {t.name for t in tools}
    assert names == {"lookup_order", "modify_order", "faq_lookup", "escalate_to_human"}


# ---------------------------------------------------------------------------
# 业务侧：意图匹配
# ---------------------------------------------------------------------------
def test_intent_match_order_query():
    intent, cfg = match_intent("我的订单 12345 啥时候到？")
    assert intent == "订单查询"
    assert "lookup_order" in cfg["allowed_tools"]


def test_intent_match_modify_order():
    intent, cfg = match_intent("我想取消订单 67890")
    assert intent == "订单修改"
    assert "modify_order" in cfg["allowed_tools"]


def test_intent_match_faq():
    intent, cfg = match_intent("你们的退货政策是啥？")
    assert intent == "政策咨询"
    assert "faq_lookup" in cfg["allowed_tools"]


def test_intent_match_escalate():
    intent, cfg = match_intent("我要投诉，转人工")
    assert intent == "转人工"
    assert cfg["allowed_tools"] == ["escalate_to_human"]


def test_intent_match_default():
    intent, cfg = match_intent("今天天气真好")
    assert intent == "其他"
    # 兜底：包含全部工具
    assert "escalate_to_human" in cfg["allowed_tools"]


def test_intent_map_covers_all_handled_intents():
    """业务侧必须覆盖至少 4 类核心意图。"""
    assert set(CS_INTENT_MAP.keys()) >= {
        "订单查询",
        "订单修改",
        "政策咨询",
        "转人工",
    }


# ---------------------------------------------------------------------------
# 引擎集成
# ---------------------------------------------------------------------------
def test_cs_agent_registers_all_tools():
    agent = build_mock_agent()
    assert isinstance(agent._registry, ToolRegistry)
    assert agent._registry.get_all_tools().__len__() == 4


def test_cs_agent_tools_description_includes_allowed():
    agent = build_mock_agent()
    desc = agent._registry.get_tools_description()
    assert "lookup_order" in desc
    assert "escalate_to_human" in desc


# ---------------------------------------------------------------------------
# 端到端：用 mock LLM 跑一遍
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_end_to_end_order_query_with_mock_llm():
    # 脚本：第一步调用 lookup_order，第二步 Final Answer
    scripted = [
        "Thought: 用户报了订单号，先查一下。\n"
        "Action: lookup_order\n"
        "Action Input: {\"order_id\": \"12345\"}\n",
        "Thought: 拿到订单信息了。\n"
        "Final Answer: 您的订单 12345 已发货，顺丰快递，预计 2026-06-12 送达。",
    ]
    agent = build_mock_agent(scripted=scripted)
    resp = await agent.run("我的订单 12345 啥时候到？")
    assert resp.success is True
    assert "12345" in resp.answer
    assert "lookup_order" in resp.tools_used
    assert resp.intent == "订单查询"
    # evaluator 给了报告
    assert resp.evaluation is not None
    assert resp.evaluation.score > 0


@pytest.mark.asyncio
async def test_end_to_end_escalate_only():
    scripted = [
        "Thought: 用户要求转人工，直接转。\n"
        "Action: escalate_to_human\n"
        "Action Input: {\"reason\": \"用户主动要求\"}\n",
        "Thought: 转人工完成。\n"
        "Final Answer: 已为您转接人工客服，预计 5 分钟内接入。",
    ]
    agent = build_mock_agent(scripted=scripted)
    resp = await agent.run("我要投诉，转人工")
    assert resp.success is True
    assert "TCK-" in resp.answer or "人工" in resp.answer
    # 业务侧意图识别：转人工 → 工具白名单只剩 escalate_to_human
    assert "modify_order" not in resp.tools_used
    assert "escalate_to_human" in resp.tools_used
