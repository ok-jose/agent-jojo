"""客服 Agent（业务侧）。

继承 BaseBusinessAgent：只定义业务相关的人设/工具/意图，
引擎层（ReAct 循环 / ToolRegistry / Evaluator / ModelRouter）全部由基类处理。
"""
from __future__ import annotations

from app.agents._base.base_agent import BaseBusinessAgent, BusinessIntent
from app.agents._base.base_agent import build_mock_agent as _build_mock_agent
from app.agents.cs_agent.prompt import (
    CS_SYSTEM_PROMPT,
    match_intent,
)
from app.agents.cs_agent.tools import build_cs_tools
from app.core.tools.base import BaseTool


# ---------------------------------------------------------------------------
# 客服 Agent 业务实现
# ---------------------------------------------------------------------------
class CustomerServiceAgent(BaseBusinessAgent):
    """客服 Agent（业务层）。"""

    system_prompt: str = CS_SYSTEM_PROMPT
    fallback_answer: str = (
        "抱歉，刚才没理解您的问题。请换个说法，或回复「人工」转接人工客服。"
    )

    def build_tools(self) -> list[BaseTool]:
        return build_cs_tools()

    def match_intent(self, query: str) -> BusinessIntent:
        name, cfg = match_intent(query)
        return BusinessIntent(
            name=name,
            allowed_tools=list(cfg["allowed_tools"]),
            system_extra=str(cfg.get("system_extra", "")),
            preferred_mode=str(cfg.get("preferred_mode", "react")),
        )


# ---------------------------------------------------------------------------
# 工厂（保持旧 import 路径兼容：tests/test_cs_agent.py 里 import build_mock_agent）
# ---------------------------------------------------------------------------
def build_cs_mock_agent(scripted: list[str] | None = None) -> CustomerServiceAgent:
    """构造一个用 mock LLM 的客服 Agent，演示/单测用。"""
    return _build_mock_agent(CustomerServiceAgent, scripted=scripted)


# 别名兼容旧 import 路径
build_mock_agent = build_cs_mock_agent
