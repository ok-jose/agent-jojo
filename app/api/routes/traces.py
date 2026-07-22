"""可观测 trace 查询 API（Stage 2）。

3 个端点：
- GET /traces        列出 trace（按时间倒序，支持过滤 + 分页）
- GET /traces/{id}   单个 trace 详情（含完整 span 树 + events）
- GET /traces/stats  聚合统计（成功率 / cost 分布 / 模型使用 / 失败原因）

注意：API 用内存里的 Tracer 列表 + PG 里的 TraceStore 双源：
- list_traces 走 PG（持久化）
- get_trace 走 PG（完整数据）
- get_stats 走 PG（聚合查询）
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.models.schemas import (
    SpanDTO,
    SpanEventDTO,
    TraceDetailDTO,
    TraceStatsDTO,
    TraceSummaryDTO,
)

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["traces"]
)


def _get_store(request: Request):
    """从 app.state 拿 TraceStore 实例（lifespan 初始化时挂上）。"""
    store = getattr(request.app.state, "trace_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="TraceStore 未初始化（PG 连接失败？）",
        )
    return store


@router.get(
    "/traces",
    response_model=list[TraceSummaryDTO],
    summary="Trace 列表（按时间倒序）",
    description="返回最近的 trace 摘要；不含 span / event 细节。",
    responses={
        200: {"description": "成功"},
        401: {"description": "未通过 API key 鉴权"},
    },
)
async def list_traces(
    request: Request,
    since: datetime | None = Query(None, description="起始时间（ISO 8601）"),
    until: datetime | None = Query(None, description="截止时间（ISO 8601）"),
    agent_name: str | None = Query(None, description="按 agent 名过滤"),
    status: str | None = Query(None, description="按状态过滤：success / failed / degraded"),
    limit: int = Query(50, ge=1, le=200, description="返回数量上限"),
    offset: int = Query(0, ge=0, description="分页偏移"),
) -> list[TraceSummaryDTO]:
    """列出最近的 trace（按 created_at 倒序）。"""
    store = _get_store(request)
    rows = await store.list_traces(
        since=since,
        until=until,
        agent_name=agent_name,
        status=status,
        limit=limit,
        offset=offset,
    )
    return [TraceSummaryDTO(**row) for row in rows]


@router.get(
    "/traces/stats",
    response_model=TraceStatsDTO,
    summary="Trace 统计聚合",
    description="按 status / agent 维度聚合，用于 Streamlit 看板汇总。",
    responses={
        200: {"description": "成功"},
        401: {"description": "未通过 API key 鉴权"},
    },
)
async def get_trace_stats(
    request: Request,
    since: datetime | None = Query(None, description="起始时间"),
    until: datetime | None = Query(None, description="截止时间"),
) -> TraceStatsDTO:
    """聚合统计：成功率 / cost / latency / 模型使用 / 失败原因。"""
    store = _get_store(request)
    data = await store.get_stats(since=since, until=until)
    return TraceStatsDTO(**data)


@router.get("/traces/{trace_id}", response_model=TraceDetailDTO)
async def get_trace_detail(trace_id: str, request: Request) -> TraceDetailDTO:
    """单个 trace 详情（含完整 span 树 + events）。"""
    store = _get_store(request)
    data = await store.get_trace(trace_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"trace_id={trace_id} 不存在")
    spans = [
        SpanDTO(
            span_id=s["span_id"],
            parent_span_id=s["parent_span_id"],
            operation=s["operation"],
            start_time=s["start_time"],
            end_time=s["end_time"],
            latency_ms=s["latency_ms"],
            attributes=s["attributes"],
            error=s["error"],
            events=[SpanEventDTO(**e) for e in s["events"]],
        )
        for s in data["spans"]
    ]
    return TraceDetailDTO(
        trace_id=data["trace_id"],
        created_at=data["created_at"],
        agent_name=data["agent_name"],
        status=data["status"],
        total_cost_usd=data["total_cost_usd"],
        total_tokens=data["total_tokens"],
        total_latency_ms=data["total_latency_ms"],
        error_summary=data["error_summary"],
        spans=spans,
    )


# ---------------------------------------------------------------------------
# 调试端点：手动触发 flush（开发用，生产可关）
# ---------------------------------------------------------------------------
@router.post("/traces/_flush", response_model=dict[str, Any])
async def manual_flush(request: Request) -> dict[str, Any]:
    """手动触发 trace flush（开发期调试用）。

    生产环境可禁用或加 admin 权限校验。
    """
    store = _get_store(request)
    tracer = getattr(request.app.state, "tracer", None)
    if tracer is None:
        raise HTTPException(status_code=503, detail="tracer 未挂载")
    dirty = tracer.snapshot_dirty()
    saved = 0
    failed_ids: list[str] = []
    for trace in dirty:
        ok = await store.save_trace(trace)
        if ok:
            saved += 1
        else:
            failed_ids.append(trace.trace_id)
    if failed_ids:
        tracer.requeue_dirty(failed_ids)
    return {
        "flushed": len(dirty),
        "saved": saved,
        "failed": len(failed_ids),
        "failed_trace_ids": failed_ids,
    }
