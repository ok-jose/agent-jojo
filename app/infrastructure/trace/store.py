"""Trace 持久化：把内存 Tracer 里的 span/event 写库 + 查询接口。

设计要点：
- save_trace 接受 Tracer 的 TraceRecord（含 spans + events），写 3 张表
- list_traces 支持过滤（时间 / agent / status / model）+ 分页
- get_trace 返回完整 span 树（含 events）
- get_stats 返回聚合统计（成功率 / cost / latency 分布 / 模型使用 / 失败原因）
- 所有异步操作走 async with session，确保 commit/rollback
- 写入失败重试 3 次后丢入 logger，不阻塞业务
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import and_, desc, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.database.models import SpanEventORM, SpanORM, TraceRecordORM
from app.infrastructure.trace.tracer import TraceRecord


class TraceStore:
    """PG-backed trace 持久化 + 查询。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    # ---------- 写入 ----------

    async def save_trace(self, trace: TraceRecord) -> bool:
        """把内存 TraceRecord 写库（含 spans + events）。

        Returns:
            True 写入成功；False 失败（已重试 3 次）。
        """
        if not trace.spans:
            return True  # 没 span 不写

        for attempt in range(3):
            try:
                async with self._session_factory() as session:
                    # 检测 dialect，PG 用 postgres insert，SQLite 用 sqlite insert
                    # （SQLAlchemy 2.0 的 on_conflict_do_update 是 dialect-specific）
                    dialect_name = session.bind.dialect.name if session.bind else "postgresql"  # type: ignore[union-attr]
                    if dialect_name == "sqlite":
                        from sqlalchemy.dialects.sqlite import insert as dialect_insert
                    elif dialect_name == "postgresql":
                        from sqlalchemy.dialects.postgresql import insert as dialect_insert
                    else:
                        # 兜底：通用 insert（不支持 on_conflict，PG/SQLite 都不会到这）
                        dialect_insert = insert  # type: ignore[assignment]
                    # 1) 写 trace_records 聚合行
                    trace_orm = TraceRecordORM(
                        trace_id=trace.trace_id,
                        created_at=datetime.fromtimestamp(trace.created_at, tz=UTC),
                        status=self._derive_status(trace),
                        total_cost_usd=self._sum_cost(trace),
                        total_tokens=self._sum_tokens(trace),
                        total_latency_ms=self._sum_latency(trace),
                        error_summary=self._first_error(trace),
                    )
                    # 用 upsert：同一个 trace 多次 flush 时不报错
                    stmt = dialect_insert(TraceRecordORM).values(
                        trace_id=trace_orm.trace_id,
                        created_at=trace_orm.created_at,
                        status=trace_orm.status,
                        total_cost_usd=trace_orm.total_cost_usd,
                        total_tokens=trace_orm.total_tokens,
                        total_latency_ms=trace_orm.total_latency_ms,
                        error_summary=trace_orm.error_summary,
                    )
                    stmt = stmt.on_conflict_do_update(
                        index_elements=[TraceRecordORM.trace_id],
                        set_={
                            "status": stmt.excluded.status,
                            "total_cost_usd": stmt.excluded.total_cost_usd,
                            "total_tokens": stmt.excluded.total_tokens,
                            "total_latency_ms": stmt.excluded.total_latency_ms,
                            "error_summary": stmt.excluded.error_summary,
                        },
                    )
                    await session.execute(stmt)

                    # 2) 写 spans（用 bulk insert + on conflict do nothing）
                    if trace.spans:
                        span_rows = [
                            {
                                "span_id": s.span_id,
                                "trace_id": s.trace_id,
                                "parent_span_id": s.parent_span_id,
                                "operation": s.operation,
                                "start_time": s.start_time,
                                "end_time": s.end_time,
                                "attributes": s.attributes,
                                "error": s.error,
                            }
                            for s in trace.spans
                        ]
                        stmt = dialect_insert(SpanORM).values(span_rows)
                        stmt = stmt.on_conflict_do_nothing(index_elements=[SpanORM.span_id])
                        await session.execute(stmt)

                        # 3) 写 events
                        # 先清掉该 trace 的所有 events（避免重复 flush 时重复）
                        await session.execute(
                            SpanEventORM.__table__.delete().where(
                                SpanEventORM.span_id.in_(
                                    select(SpanORM.span_id).where(
                                        SpanORM.trace_id == trace.trace_id
                                    )
                                )
                            )
                        )
                        event_rows: list[dict[str, Any]] = []
                        for span in trace.spans:
                            for evt in span.events:
                                event_rows.append(
                                    {
                                        "span_id": span.span_id,
                                        "timestamp": evt.timestamp,
                                        "name": evt.name,
                                        "attributes": evt.attributes,
                                    }
                                )
                        if event_rows:
                            stmt = dialect_insert(SpanEventORM).values(event_rows)
                            await session.execute(stmt)

                    await session.commit()
                    return True
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "save_trace 失败 (attempt {}/3) trace={} error={}",
                    attempt + 1,
                    trace.trace_id,
                    exc,
                )
                if attempt < 2:
                    await asyncio.sleep(0.1 * (2**attempt))  # 指数退避
                else:
                    logger.exception("save_trace 最终失败 trace={}", trace.trace_id)
                    return False
        return False

    # ---------- 查询 ----------

    async def list_traces(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        agent_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """列出 trace（按 created_at 倒序）。"""
        async with self._session_factory() as session:
            stmt = select(TraceRecordORM).order_by(desc(TraceRecordORM.created_at))
            conditions = []
            if since is not None:
                conditions.append(TraceRecordORM.created_at >= since)
            if until is not None:
                conditions.append(TraceRecordORM.created_at <= until)
            if agent_name is not None:
                conditions.append(TraceRecordORM.agent_name == agent_name)
            if status is not None:
                conditions.append(TraceRecordORM.status == status)
            if conditions:
                stmt = stmt.where(and_(*conditions))
            stmt = stmt.limit(limit).offset(offset)
            result = await session.execute(stmt)
            rows = result.scalars().all()
            return [
                {
                    "trace_id": r.trace_id,
                    "created_at": r.created_at.isoformat(),
                    "agent_name": r.agent_name,
                    "status": r.status,
                    "total_cost_usd": r.total_cost_usd,
                    "total_tokens": r.total_tokens,
                    "total_latency_ms": r.total_latency_ms,
                    "error_summary": r.error_summary,
                }
                for r in rows
            ]

    async def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        """获取完整 trace（含 spans + events）。"""
        async with self._session_factory() as session:
            stmt = (
                select(TraceRecordORM, SpanORM, SpanEventORM)
                .outerjoin(SpanORM, SpanORM.trace_id == TraceRecordORM.trace_id)
                .outerjoin(SpanEventORM, SpanEventORM.span_id == SpanORM.span_id)
                .where(TraceRecordORM.trace_id == trace_id)
                .order_by(SpanORM.start_time, SpanEventORM.timestamp)
            )
            result = await session.execute(stmt)
            rows = result.all()
            if not rows:
                return None

            # 第一行就是 TraceRecordORM
            trace_orm = rows[0][0]
            spans_dict: dict[str, dict[str, Any]] = {}
            for _, span_orm, evt_orm in rows:
                if span_orm is None:
                    continue
                if span_orm.span_id not in spans_dict:
                    spans_dict[span_orm.span_id] = {
                        "span_id": span_orm.span_id,
                        "parent_span_id": span_orm.parent_span_id,
                        "operation": span_orm.operation,
                        "start_time": span_orm.start_time,
                        "end_time": span_orm.end_time,
                        "latency_ms": (
                            round((span_orm.end_time - span_orm.start_time) * 1000, 2)
                            if span_orm.end_time
                            else None
                        ),
                        "attributes": span_orm.attributes,
                        "error": span_orm.error,
                        "events": [],
                    }
                if evt_orm is not None:
                    spans_dict[span_orm.span_id]["events"].append(
                        {
                            "name": evt_orm.name,
                            "timestamp": evt_orm.timestamp,
                            "attributes": evt_orm.attributes,
                        }
                    )

            return {
                "trace_id": trace_orm.trace_id,
                "created_at": trace_orm.created_at.isoformat(),
                "agent_name": trace_orm.agent_name,
                "status": trace_orm.status,
                "total_cost_usd": trace_orm.total_cost_usd,
                "total_tokens": trace_orm.total_tokens,
                "total_latency_ms": trace_orm.total_latency_ms,
                "error_summary": trace_orm.error_summary,
                "spans": list(spans_dict.values()),
            }

    async def get_stats(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, Any]:
        """聚合统计：成功率 / cost / latency / 模型使用 / 失败原因。"""
        async with self._session_factory() as session:
            dialect_name = session.bind.dialect.name if session.bind else "postgresql"  # type: ignore[union-attr]

            # 公共条件（时间窗）
            conditions = []
            if since is not None:
                conditions.append(TraceRecordORM.created_at >= since)
            if until is not None:
                conditions.append(TraceRecordORM.created_at <= until)

            # 总数 / cost / tokens（不嵌套 subquery，直接 where）
            count_stmt = select(
                func.count(TraceRecordORM.trace_id),
                func.coalesce(func.sum(TraceRecordORM.total_cost_usd), 0.0),
                func.coalesce(func.sum(TraceRecordORM.total_tokens), 0),
            )
            if conditions:
                count_stmt = count_stmt.where(and_(*conditions))
            total_count, total_cost, total_tokens = (await session.execute(count_stmt)).one()
            total_count = int(total_count or 0)
            total_cost = float(total_cost or 0.0)
            total_tokens = int(total_tokens or 0)

            # status 分组
            status_stmt = select(TraceRecordORM.status, func.count(TraceRecordORM.trace_id))
            if conditions:
                status_stmt = status_stmt.where(and_(*conditions))
            status_stmt = status_stmt.group_by(TraceRecordORM.status)
            status_breakdown = dict((await session.execute(status_stmt)).all())

            # JSON 字段提取（dialect-agnostic）：
            # PG: attributes->>'model_id'（astext）
            # SQLite: json_extract(attributes, '$.model_id')
            if dialect_name == "sqlite":
                model_id_expr = func.json_extract(SpanORM.attributes, "$.model_id")
                failure_reason_expr = func.json_extract(SpanEventORM.attributes, "$.reason")
            else:
                # PG + 其他（MySQL JSON 等也可 fallback 到 astext）
                model_id_expr = SpanORM.attributes["model_id"].astext  # type: ignore[attr-defined]
                failure_reason_expr = SpanEventORM.attributes["reason"].astext  # type: ignore[attr-defined]

            # 模型使用分布
            model_count_stmt = (
                select(model_id_expr, func.count(SpanORM.span_id))
                .where(SpanORM.operation == "llm.call")
                .where(model_id_expr.isnot(None))
                .group_by(model_id_expr)
            )
            if conditions:
                model_count_stmt = model_count_stmt.join(
                    TraceRecordORM, SpanORM.trace_id == TraceRecordORM.trace_id
                ).where(and_(*conditions))
            model_usage_rows = (await session.execute(model_count_stmt)).all()
            model_usage = {row[0]: row[1] for row in model_usage_rows if row[0]}

            # 失败原因分布
            failure_count_stmt = (
                select(failure_reason_expr, func.count(SpanEventORM.id))
                .where(SpanEventORM.name.in_(["model_skipped", "circuit_reject"]))
                .where(failure_reason_expr.isnot(None))
                .group_by(failure_reason_expr)
            )
            if conditions:
                failure_count_stmt = (
                    failure_count_stmt.join(SpanORM, SpanEventORM.span_id == SpanORM.span_id)
                    .join(TraceRecordORM, SpanORM.trace_id == TraceRecordORM.trace_id)
                    .where(and_(*conditions))
                )
            failure_rows = (await session.execute(failure_count_stmt)).all()
            failure_breakdown = {row[0]: row[1] for row in failure_rows if row[0]}

            return {
                "total_traces": total_count,
                "status_breakdown": status_breakdown,
                "success_rate": (
                    status_breakdown.get("success", 0) / total_count if total_count > 0 else 0.0
                ),
                "total_cost_usd": total_cost,
                "avg_cost_usd": total_cost / total_count if total_count > 0 else 0.0,
                "total_tokens": total_tokens,
                "avg_tokens": total_tokens / total_count if total_count > 0 else 0,
                "model_usage": model_usage,
                "failure_breakdown": failure_breakdown,
            }

    # ---------- 聚合 helper ----------

    @staticmethod
    def _derive_status(trace: TraceRecord) -> str:
        """从 span 状态推导 trace status：success / failed / degraded。"""
        root_span = next(
            (s for s in trace.spans if s.parent_span_id is None),
            None,
        )
        if root_span is None:
            return "unknown"
        # 1. root span 有 error → failed
        if root_span.error:
            return "failed"
        # 2. 任意 model_router.chat span 失败（success=False） → failed
        for s in trace.spans:
            if s.operation == "model_router.chat" and s.attributes.get("success") is False:
                return "failed"
        # 3. 任意 model_router.chat span 降级（fallbacks>0）→ degraded
        for s in trace.spans:
            if s.operation == "model_router.chat" and s.attributes.get("fallbacks", 0) > 0:
                return "degraded"
        return "success"

    @staticmethod
    def _sum_cost(trace: TraceRecord) -> float:
        """取最后一个 model_router.chat span 的 cost（聚合层），避免 llm.call 子 span 重复。

        注：upsert 时同一 trace 可能有多次 chat 调用，每次的 model_router.chat span 都会留下，
        取最后一个保证反映"最终"调用状态。
        """
        last = 0.0
        for s in trace.spans:
            if s.operation == "model_router.chat":
                last = float(s.attributes.get("cost_usd", 0.0))
        return last

    @staticmethod
    def _sum_tokens(trace: TraceRecord) -> int:
        """取最后一个 model_router.chat span 的 tokens（聚合层）。"""
        last = 0
        for s in trace.spans:
            if s.operation == "model_router.chat":
                last = int(s.attributes.get("total_tokens", 0))
        return last

    @staticmethod
    def _sum_latency(trace: TraceRecord) -> int:
        """root span 的 latency（毫秒，整数）。"""
        root = next((s for s in trace.spans if s.parent_span_id is None), None)
        if root is None or root.end_time is None:
            return 0
        return int((root.end_time - root.start_time) * 1000)

    @staticmethod
    def _first_error(trace: TraceRecord) -> str | None:
        """取第一个有 error 的 span 的 error 文本（去重避免过长）。"""
        for s in trace.spans:
            if s.error:
                return s.error[:500]
        return None
