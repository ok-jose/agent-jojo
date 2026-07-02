"""HR Agent 总装（业务侧）。继承 BaseBusinessAgent。"""
from __future__ import annotations

from app.agents._base.base_agent import BaseBusinessAgent, BusinessIntent
from app.agents._base.base_agent import build_mock_agent as _build_mock_agent
from app.agents.hr_agent.prompt import HR_SYSTEM_PROMPT, match_intent
from app.agents.hr_agent.tools import build_hr_tools
from app.core.tools.base import BaseTool


class HRAgent(BaseBusinessAgent):
    """HR 招聘 Agent（业务层）。"""

    system_prompt: str = HR_SYSTEM_PROMPT
    fallback_answer: str = (
        "抱歉没理解您的需求。请明确说明：找人 / 查岗位 / 安排面试 / 转 HR。"
    )

    def build_tools(self) -> list[BaseTool]:
        return build_hr_tools()

    def match_intent(self, query: str) -> BusinessIntent:
        return match_intent(query)


def build_hr_mock_agent(scripted: list[str] | None = None) -> HRAgent:
    """构造一个用 mock LLM 的 HR Agent，演示/单测用。"""
    return _build_mock_agent(HRAgent, scripted=scripted)
