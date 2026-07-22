"""业务 Agent 路由：暴露 app/agents/ 下的 HR / CS Agent 为 FastAPI endpoint。

为什么单独一个 router 而不是塞进 chat.py：
- chat.py 是"v0.1.0 简单对话 + RAG"入口，业务 Agent 是"v0.2.0 完整 Harness"入口，
  两条线互相独立，避免互相污染。
- chat.py 不知道 AgentOrchestrator/ReAct/Planner/Evaluator；业务 Agent 路由也不该掺 RAG。

endpoint：
- GET  /agents              列出可用业务 Agent 元信息
- GET  /agents/{name}       查看单个 Agent 的工具 + prompt 预览
- POST /agents/{name}/invoke 调用 Agent（异步跑 ReAct 循环）
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from loguru import logger

from app.agents._base.base_agent import BaseBusinessAgent
from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.api.routes.chat import _get_router
from app.models.schemas import (
    AgentInvokeRequest,
    AgentInvokeResponse,
    AgentListItem,
    AgentListResponse,
    EvaluationReportDTO,
)

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["agents"]
)

# Agent 注册表：name → (Agent 类, 显示名, 描述)
# 新增业务 Agent 时只在这里加一行，路由层自动暴露。
_AGENT_REGISTRY: dict[str, dict[str, Any]] = {
    "hr": {
        "class": "app.agents.hr_agent.agent.HRAgent",
        "display_name": "HR 招聘助手",
        "description": "处理找人、查岗位、安排面试、转 HR 等 HR 招聘场景",
    },
    "cs": {
        "display_name": "电商客服",
        "class": "app.agents.cs_agent.agent.CustomerServiceAgent",
        "description": "处理订单查询、物流、退换货、转人工等电商客服场景",
    },
}

# 懒加载单例：避免每个请求都重建工具链 + 熔断器 + evaluator
_agent_singletons: dict[str, BaseBusinessAgent] = {}


def _load_agent_class(qualified_path: str) -> type[BaseBusinessAgent]:
    """按 'app.agents.xxx.YYY' 路径动态 import Agent 类。

    为什么用动态 import 而不是在文件顶部静态 import：
    - 业务 Agent 数量未来会增加（HR/CS 之外可能有更多），静态 import 会让 main.py 启动变慢
    - 懒加载 = 只在首次访问该 Agent 时才 import + 构造实例
    """
    module_path, _, class_name = qualified_path.rpartition(".")
    import importlib

    module = importlib.import_module(module_path)
    return getattr(module, class_name)


def _get_agent(name: str) -> BaseBusinessAgent:
    """懒加载获取业务 Agent 单例。

    设计要点：
    - 复用 chat.py 的 ModelRouter 单例（同一个 AsyncOpenAI 客户端 + 同一套熔断器）
    - 第一次访问时构造并缓存；后续请求直接复用
    - 失败时返回 503（和 chat.py 一致的语义：依赖没准备好就别硬上）
    """
    if name in _agent_singletons:
        return _agent_singletons[name]

    if name not in _AGENT_REGISTRY:
        raise HTTPException(status_code=404, detail=f"未注册的 Agent: {name}")

    try:
        model_router = _get_router()  # 复用 chat.py 的单例（共享 HTTP 连接池）
    except HTTPException:
        # chat.py 在没配置 OPENAI_API_KEY 时会 raise 503，这里直接透传
        raise

    agent_cls = _load_agent_class(_AGENT_REGISTRY[name]["class"])
    _agent_singletons[name] = agent_cls(model_router=model_router)
    logger.info("业务 Agent [{}] 已初始化", name)
    return _agent_singletons[name]


@router.get(
    "/agents",
    response_model=AgentListResponse,
    summary="业务 Agent 列表",
    description="返回内置/已注册的 agent 名称 + 描述 + 工具清单",
    responses={
        200: {"description": "成功"},
        401: {"description": "未通过 API key 鉴权"},
    },
)
async def list_agents() -> AgentListResponse:
    """列出所有可用业务 Agent。"""
    items: list[AgentListItem] = []
    for name, meta in _AGENT_REGISTRY.items():
        try:
            agent = _get_agent(name)
            tools = [t.name for t in agent._registry.get_all_tools()]
            prompt_preview = agent.system_prompt[:200]
        except HTTPException:
            # 还没初始化（比如没配 key），元信息降级返回
            tools = []
            prompt_preview = "（Agent 未初始化，请配置 OPENAI_API_KEY）"
        items.append(
            AgentListItem(
                name=name,
                display_name=meta["display_name"],
                description=meta["description"],
                tools=tools,
                system_prompt_preview=prompt_preview,
            )
        )
    return AgentListResponse(agents=items, total=len(items))


@router.get(
    "/agents/{name}",
    response_model=AgentListItem,
    summary="单个 Agent 元信息",
    description="含 prompt / model / tools 配置",
    responses={
        200: {"description": "成功"},
        401: {"description": "未通过 API key 鉴权"},
        404: {"description": "agent 不存在"},
    },
)
async def get_agent(name: str = Path(..., description="Agent 注册名")) -> AgentListItem:
    """查看单个 Agent 元信息：工具列表 + system_prompt 预览。"""
    if name not in _AGENT_REGISTRY:
        raise HTTPException(status_code=404, detail=f"未注册的 Agent: {name}")
    meta = _AGENT_REGISTRY[name]
    agent = _get_agent(name)
    return AgentListItem(
        name=name,
        display_name=meta["display_name"],
        description=meta["description"],
        tools=[t.name for t in agent._registry.get_all_tools()],
        system_prompt_preview=agent.system_prompt[:200],
    )


@router.post("/agents/{name}/invoke", response_model=AgentInvokeResponse)
async def invoke_agent(
    request: Request,  # noqa: ARG001  # 预留：未来从 app.state 读 tracer
    payload: AgentInvokeRequest,
    name: str = Path(..., description="Agent 注册名"),
) -> AgentInvokeResponse:
    """调用业务 Agent 跑一次 ReAct 循环，返回最终答案 + 评估报告。

    链路：HTTP → invoke_agent → BaseBusinessAgent.run() →
          match_intent → LLM Thought→Action→Observation 循环 → Evaluator 8 维打分 → 响应

    性能：一次完整 ReAct 调用通常 3~10s（取决于 LLM 延迟和步数），适合异步长任务；
    不建议前端用 SSE，因为 Agent 内部 step 流式输出和 chat 的 SSE 协议不一致。
    """
    if name not in _AGENT_REGISTRY:
        raise HTTPException(status_code=404, detail=f"未注册的 Agent: {name}")

    agent = _get_agent(name)
    try:
        biz_resp = await agent.run(payload.query, session_id=payload.session_id)
    except Exception as exc:
        logger.exception("Agent [{}] 调用失败: {}", name, exc)
        raise HTTPException(status_code=500, detail=f"Agent 调用失败: {exc!s}") from exc

    # dataclass → Pydantic 转换
    eval_dto: EvaluationReportDTO | None = None
    if biz_resp.evaluation is not None:
        eval_dto = EvaluationReportDTO(**biz_resp.evaluation.to_dict())

    return AgentInvokeResponse(
        answer=biz_resp.answer,
        intent=biz_resp.intent,
        success=biz_resp.success,
        trace_id=biz_resp.trace_id,
        tools_used=biz_resp.tools_used,
        evaluation=eval_dto,
        steps=biz_resp.steps,
        error=biz_resp.error,
    )
