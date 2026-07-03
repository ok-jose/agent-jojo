"""HR 工具集（业务侧）。

工具覆盖 HR 招聘场景的常见子任务：
- search_candidates: 简历库搜索（按技能/经验年限）
- get_candidate_detail: 看候选人详情
- schedule_interview: 排面试（mock）
- check_position_status: 查岗位招聘进度
- escalate_to_recruiter: 转招聘 HR（mock 工单）
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.tools.base import BaseTool, ToolParameter

# ---------------------------------------------------------------------------
# Mock 数据池
# ---------------------------------------------------------------------------
_MOCK_CANDIDATES: dict[str, dict[str, Any]] = {
    "c001": {
        "id": "c001",
        "name": "张明",
        "years": 6,
        "current": "字节跳动 · 后端开发",
        "skills": ["Python", "Go", "Kafka", "MySQL"],
        "expected_salary": "45-60k",
        "status": "在职观望",
    },
    "c002": {
        "id": "c002",
        "name": "李婷",
        "years": 3,
        "current": "美团 · 前端开发",
        "skills": ["Vue3", "TypeScript", "WebGL"],
        "expected_salary": "30-40k",
        "status": "在职观望",
    },
    "c003": {
        "id": "c003",
        "name": "王浩",
        "years": 8,
        "current": "阿里云 · 高级开发",
        "skills": ["Java", "Spring Cloud", "Kubernetes", "PostgreSQL"],
        "expected_salary": "70-90k",
        "status": "看机会",
    },
}

_MOCK_POSITIONS: dict[str, dict[str, Any]] = {
    "P-2024-001": {
        "id": "P-2024-001",
        "title": "高级后端工程师（AI 方向）",
        "team": "基础架构",
        "open_date": "2026-05-01",
        "headcount": 2,
        "applied": 47,
        "interviewed": 8,
        "offered": 1,
        "status": "招聘中",
    },
    "P-2024-002": {
        "id": "P-2024-002",
        "title": "前端工程师（可视化方向）",
        "team": "数据产品",
        "open_date": "2026-04-15",
        "headcount": 3,
        "applied": 62,
        "interviewed": 12,
        "offered": 2,
        "status": "招聘中",
    },
}


# ---------------------------------------------------------------------------
# 工具 1: 简历库搜索
# ---------------------------------------------------------------------------
class SearchCandidatesTool(BaseTool):
    """根据技能关键词、经验年限、状态筛选候选人。"""

    name = "search_candidates"
    description = (
        "在简历库中搜索候选人。可按 skill（技能关键词，必填）、"
        "min_years（最低经验年数，可选）、max_results（最多返回几条，默认 5）。"
    )

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="skill",
                type="string",
                description="技能关键词，如 'Python'、'Vue'、'Kubernetes'",
                required=True,
            ),
            ToolParameter(
                name="min_years",
                type="integer",
                description="最低经验年数（可选）",
                required=False,
            ),
            ToolParameter(
                name="max_results",
                type="integer",
                description="最多返回条数（默认 5）",
                required=False,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        # 兼容多种字段名:skill / keyword / query / candidate_name / name
        # 实际场景里 LLM 经常先拿到候选人姓名(从上下文),此时应允许按姓名搜,
        # 而不是直接报"skill 不能为空"让 LLM 卡死。后续 130-134 行的 elif 分支会兜住 name 匹配。
        skill: str = str(
            kwargs.get("skill")
            or kwargs.get("keyword")
            or kwargs.get("query")
            or kwargs.get("candidate_name")
            or kwargs.get("name")
            or ""
        ).strip()
        min_years_raw = kwargs.get("min_years") or kwargs.get("minYears") or 0
        min_years: int = int(min_years_raw) if min_years_raw else 0
        max_results_raw = kwargs.get("max_results") or kwargs.get("maxResults") or 5
        max_results: int = int(max_results_raw) if max_results_raw else 5

        if not skill:
            return (
                "错误: 至少需要提供一个搜索关键词(skill / candidate_name / name 之一)。"
                "可调用 get_position_status 先查岗位要求,再按要求搜技能关键词。"
            )

        skill_l = skill.lower()
        matches: list[dict[str, Any]] = []
        for c in _MOCK_CANDIDATES.values():
            if any(skill_l in s.lower() for s in c["skills"]) and c["years"] >= min_years:
                matches.append(c)
            elif skill_l in c["name"].lower():
                matches.append(c)

        if not matches:
            return (
                f"未找到 skill=[{skill}] min_years>={min_years} 的候选人。"
                f"可尝试放宽条件，或回复「转 HR」人工推荐。"
            )

        matches = matches[:max_results]
        lines = [f"找到 {len(matches)} 位候选人（按相关度）："]
        for c in matches:
            skills = " / ".join(c["skills"])
            lines.append(
                f"- [{c['id']}] {c['name']} · {c['years']}年 · {c['current']}\n"
                f"  技能: {skills}\n"
                f"  期望: {c['expected_salary']} · 状态: {c['status']}"
            )
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 工具 2: 候选人详情
# ---------------------------------------------------------------------------
class GetCandidateDetailTool(BaseTool):
    """根据候选人 ID 查看完整简历。"""

    name = "get_candidate_detail"
    description = "查看指定候选人 ID 的完整简历。"

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="candidate_id",
                type="string",
                description="候选人 ID，如 'c001'",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        cid: str = str(
            kwargs.get("candidate_id")
            or kwargs.get("candidateId")
            or kwargs.get("id")
            or ""
        ).strip().lower()
        c = _MOCK_CANDIDATES.get(cid)
        if c is None:
            return (
                f"未找到候选人 [{kwargs.get('candidate_id', '')}]。\n"
                f"请先调 search_candidates 获取 ID。"
            )
        return (
            f"=== 候选人 [{c['id']}] 详细简历 ===\n"
            f"姓名: {c['name']}\n"
            f"经验: {c['years']} 年\n"
            f"当前: {c['current']}\n"
            f"技能: {', '.join(c['skills'])}\n"
            f"期望薪资: {c['expected_salary']}\n"
            f"状态: {c['status']}"
        )


# ---------------------------------------------------------------------------
# 工具 3: 排面试
# ---------------------------------------------------------------------------
class ScheduleInterviewTool(BaseTool):
    """为候选人排面试（mock：返回排期回执）。"""

    name = "schedule_interview"
    description = (
        "为候选人排面试，需提供 candidate_id、position_id、preferred_time（ISO 8601）。"
    )

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="candidate_id",
                type="string",
                description="候选人 ID",
                required=True,
            ),
            ToolParameter(
                name="position_id",
                type="string",
                description="岗位 ID",
                required=True,
            ),
            ToolParameter(
                name="preferred_time",
                type="string",
                description="候选人期望面试时间，ISO 8601 如 '2026-06-15T14:00'",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        cid: str = str(
            kwargs.get("candidate_id")
            or kwargs.get("candidateId")
            or ""
        ).strip()
        pid: str = str(
            kwargs.get("position_id")
            or kwargs.get("positionId")
            or ""
        ).strip()
        pt: str = str(
            kwargs.get("preferred_time")
            or kwargs.get("preferredTime")
            or kwargs.get("time")
            or ""
        ).strip()

        if not all([cid, pid, pt]):
            return "错误: candidate_id / position_id / preferred_time 都不能为空。"

        if cid not in _MOCK_CANDIDATES:
            return f"候选人 [{cid}] 不存在。"
        if pid not in _MOCK_POSITIONS:
            return f"岗位 [{pid}] 不存在。"

        interview_id = f"IV-{uuid.uuid4().hex[:6].upper()}"
        return (
            f"✅ 面试已安排\n"
            f"面试单: {interview_id}\n"
            f"候选人: [{cid}] {_MOCK_CANDIDATES[cid]['name']}\n"
            f"岗位: [{pid}] {_MOCK_POSITIONS[pid]['title']}\n"
            f"时间: {pt}（需 HR 复核候选人日历）\n"
            f"已发邮件提醒候选人。"
        )


# ---------------------------------------------------------------------------
# 工具 4: 岗位状态
# ---------------------------------------------------------------------------
class CheckPositionStatusTool(BaseTool):
    """查岗位当前招聘进度。"""

    name = "check_position_status"
    description = "查询指定岗位 ID 的招聘进度（投递/面试/已发 offer）。"

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="position_id",
                type="string",
                description="岗位 ID，如 'P-2024-001'",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        pid: str = str(
            kwargs.get("position_id")
            or kwargs.get("positionId")
            or ""
        ).strip()
        p = _MOCK_POSITIONS.get(pid)
        if p is None:
            return f"未找到岗位 [{pid}]。"
        return (
            f"岗位 {p['id']} · {p['title']}\n"
            f"团队: {p['team']}\n"
            f"开放: {p['open_date']} · 状态: {p['status']}\n"
            f"HC: {p['headcount']} · 投递: {p['applied']} · "
            f"面试: {p['interviewed']} · 已发 offer: {p['offered']}"
        )


# ---------------------------------------------------------------------------
# 工具 5: 转 HR
# ---------------------------------------------------------------------------
class EscalateToRecruiterTool(BaseTool):
    """将会话升级到招聘 HR（mock：建工单）。"""

    name = "escalate_to_recruiter"
    description = "把当前问题转给招聘 HR。参数 reason 简要说明。"

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="reason",
                type="string",
                description="转接原因（用户原话或简要总结）",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        reason: str = str(kwargs.get("reason", "")).strip() or "未提供原因"
        ticket = f"HR-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"
        return (
            f"✅ 已创建 HR 工单 {ticket}，招聘 HR 会在 1 个工作日内联系。\n"
            f"原因: {reason}"
        )


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------
def build_hr_tools() -> list[BaseTool]:
    return [
        SearchCandidatesTool(),
        GetCandidateDetailTool(),
        ScheduleInterviewTool(),
        CheckPositionStatusTool(),
        EscalateToRecruiterTool(),
    ]
