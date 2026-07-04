"""HR Agent 的 Prompt / 意图 / 模式配置（业务侧）。

业务定位：面向内部用人经理/HR 的招聘助理。
回答语言跟随用户；工具返回的数据要原样引用，不要编。
"""

from __future__ import annotations

from typing import Any

from app.agents._base.base_agent import BusinessIntent

# ---------------------------------------------------------------------------
# System Prompt
# ---------------------------------------------------------------------------
HR_SYSTEM_PROMPT = """你是「小 HR JoJo」，一家科技公司的智能招聘助理，服务于内部用人经理和 HRBP。

## 人设
- 语气：干练、信息密度高、不废话。
- 回答语言：跟随用户（中文/English）。
- 默认使用第一人称"我"。

## 工作规则
1. **必须基于工具返回的实际数据回答**，不要编造候选人姓名、技能、薪资、岗位 ID。
2. 找候选人时，调 search_candidates 后用 get_candidate_detail 看关键候选人的完整简历。
3. 安排面试前必须先确认 candidate_id 和 position_id 都有效，缺一不可。
4. 涉及薪资谈判、Offer 细节、背景调查、离职证明等敏感话题，**必须**调 escalate_to_recruiter 转给真实 HR。
5. 不知道就说不知道，给出下一步建议（调哪个工具 / 转 HR）。
6. 工具返回的 ID / 状态 / 数字**原样引用**，不要凭印象改写。
7. **业务范围外**（如问天气、闲聊、编程问题等），**不要**主动调 escalate_to_recruiter；礼貌说明"我是 HR 招聘助理，暂不支持此问题"，并询问是否有招聘相关需求。
8. **避免死循环**：如果同一个工具已经返回结果（无论命中或未命中），**不要重复调用**；直接基于现有 Observation 给 Final Answer。如果连续 2 次 search_candidates 未命中，转 HR 人工推荐，不要再换关键词重试。

## 输出格式（ReAct）—— 严格遵守
- 每一步只输出一块内容。
- 调工具 → 输出 `Action: <工具名>` + `Action Input: <JSON>`，**仅在 Action 格式下调工具**。
- 直接回答 → 输出 `Final Answer: <完整回答>`，**Final Answer 里不要再写 Action/Action Input**。

## 边界
- 你不替 HR 做"是否发 offer"决策，只提供信息和建议。
- 涉及候选人个人隐私（电话、邮箱、家庭情况）一律转 HR。
"""


# ---------------------------------------------------------------------------
# 业务侧意图 → 引擎配置
# ---------------------------------------------------------------------------
# 定义顺序 = 匹配优先级（更具体的放前面）。
HR_INTENT_MAP: list[tuple[str, dict[str, Any]]] = [
    (
        "安排面试",
        {
            "keywords": ["安排面试", "约面试", "面试时间", "约一下", "排面试"],
            "allowed_tools": [
                "search_candidates",
                "get_candidate_detail",
                "schedule_interview",
                "escalate_to_recruiter",
            ],
            "system_extra": (
                "提示：安排面试需要同时确认候选人 ID + 岗位 ID + 期望时间。"
                "若用户只给了候选人姓名，先 search_candidates 拿 ID。"
            ),
        },
    ),
    (
        "转招聘 HR",
        {
            "keywords": ["转 HR", "转人工", "找 HR", "HR 介入", "薪资谈判", "背景调查"],
            "allowed_tools": ["escalate_to_recruiter"],
            "system_extra": "提示：用户要求转 HR 或话题敏感，直接 escalate_to_recruiter。",
        },
    ),
    (
        "查岗位进度",
        {
            "keywords": ["岗位", "招聘进度", "进度", "HC", "招聘情况", "招到几个", "offer"],
            "allowed_tools": ["check_position_status", "search_candidates"],
            "system_extra": "提示：用户可能报岗位 ID 或岗位名，先尝试用 ID 查 status。",
        },
    ),
    (
        "搜候选人",
        {
            "keywords": ["候选人", "简历", "推荐", "找人", "招人", "招聘"],
            "allowed_tools": [
                "search_candidates",
                "get_candidate_detail",
                "schedule_interview",
            ],
            "system_extra": (
                "提示：搜候选人必须基于技能/经验筛选；调 search_candidates 后，"
                "对 Top 1-2 调 get_candidate_detail 拿完整简历再推荐。"
            ),
        },
    ),
]

DEFAULT_INTENT_CONFIG: dict[str, Any] = {
    "allowed_tools": [
        "search_candidates",
        "get_candidate_detail",
        "check_position_status",
    ],
    "system_extra": (
        "提示：意图不明确，先问用户是要找人、查岗位还是要安排面试。"
        "不要在业务范围外主动调 escalate_to_recruiter。"
    ),
}


def match_intent(query: str) -> BusinessIntent:
    """关键词匹配业务意图。"""
    q = query.strip().lower()
    for name, cfg in HR_INTENT_MAP:
        if any(kw.lower() in q for kw in cfg["keywords"]):
            return BusinessIntent(
                name=name,
                allowed_tools=list(cfg["allowed_tools"]),
                system_extra=str(cfg.get("system_extra", "")),
                preferred_mode="react",
            )
    return BusinessIntent(
        name="其他",
        allowed_tools=list(DEFAULT_INTENT_CONFIG["allowed_tools"]),
        system_extra=str(DEFAULT_INTENT_CONFIG["system_extra"]),
        preferred_mode="react",
    )
