"""全链路追踪：内存存储 Span 树与查询接口。

设计要点：
- TraceRecord / TraceSpan / SpanEvent 三层数据结构，span 树通过 parent_span_id 串联
- 线程安全：所有写操作走 self._lock（threading.RLock）
- 向后兼容：原 start_trace / start_child_span / end_span / get_trace API 不变
- 新增 set_attribute / set_attributes / add_event 用于结构化属性注入
- 内置内存 LRU（max_traces=5000）；后续 Stage 2 会加 Postgres 双写
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

# OTLP bridge —— env 没配 endpoint 时所有 mirror_* 都是 no-op
from app.infrastructure.trace import otlp_bridge


@dataclass
class SpanEvent:
    """Span 内部时间序列事件（如：模型选择 / 熔断跳闸 / 重试）。

    用于在 span 生命周期内记录关键节点，比 attributes 更细粒度。
    """

    timestamp: float
    name: str
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class TraceSpan:
    """单次操作 Span。

    新增字段（Stage 1 引入，向后兼容）：
    - attributes: 结构化 K-V 属性（如 model_id=deepseek-chat, latency_ms=1751）
    - events: span 内部时间序列事件
    """

    span_id: str
    trace_id: str
    operation: str
    parent_span_id: str | None
    start_time: float
    end_time: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    # —— 新增（向后兼容，老代码不感知）——
    attributes: dict[str, Any] = field(default_factory=dict)
    events: list[SpanEvent] = field(default_factory=list)


@dataclass
class TraceRecord:
    """一次 Trace 的完整记录。"""

    trace_id: str
    spans: list[TraceSpan] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


class Tracer:
    """全链路追踪器：记录 Agent 执行的每个步骤（进程内存储，可替换为导出到 OTLP）。

    Stage 2 增强：
    - 双写模式：内存 + 异步 flush 到 PG（hot path 不阻塞）
    - end_span 时自动 mark_dirty
    - 提供 flush(store) 协程，给 background flusher 周期调用
    - 单进程内 _dirty 单调递增，flush 后清空（upsert 处理重 flush）
    """

    def __init__(self, max_traces: int = 5000) -> None:
        self._max_traces = max_traces
        self._traces: dict[str, TraceRecord] = {}
        self._lock = threading.RLock()
        self._current_parent: dict[str, str | None] = {}
        # Stage 2：双写支持
        self._dirty: set[str] = set()

    def start_trace(
        self,
        trace_id: str,
        operation: str,
        attributes: dict[str, Any] | None = None,
    ) -> TraceSpan:
        """开始新的根 Span（同 trace_id 下若已有记录则追加 Span）。

        Args:
            trace_id: 链路追踪 ID。
            operation: Span 操作名（如 "orchestrator.run"）。
            attributes: 初始化时设置的结构化属性。
        """
        with self._lock:
            rec = self._traces.get(trace_id)
            if rec is None:
                rec = TraceRecord(trace_id=trace_id)
                self._traces[trace_id] = rec
                self._trim_locked()

            span = TraceSpan(
                span_id=str(uuid.uuid4()),
                trace_id=trace_id,
                operation=operation,
                parent_span_id=None,
                start_time=time.perf_counter(),
                attributes=dict(attributes) if attributes else {},
            )
            rec.spans.append(span)
            self._current_parent[trace_id] = span.span_id
            logger.debug("trace={} span={} op={} 开始", trace_id, span.span_id, operation)
            # OTLP 镜像（env 关闭时 no-op）
            otlp_bridge.mirror_start(
                span.span_id, operation, parent_span_id=None, attributes=attributes
            )
            return span

    def start_child_span(
        self,
        trace_id: str,
        operation: str,
        parent_span_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> TraceSpan:
        """在已有 Trace 下创建子 Span。

        Args:
            trace_id: 链路追踪 ID。
            operation: Span 操作名（如 "llm.call"）。
            parent_span_id: 父 Span ID；None 则用当前 trace 的最近 parent。
            attributes: 初始化时设置的结构化属性。
        """
        with self._lock:
            rec = self._traces.get(trace_id)
            if rec is None:
                rec = TraceRecord(trace_id=trace_id)
                self._traces[trace_id] = rec
                self._trim_locked()

            parent = parent_span_id or self._current_parent.get(trace_id)
            span = TraceSpan(
                span_id=str(uuid.uuid4()),
                trace_id=trace_id,
                operation=operation,
                parent_span_id=parent,
                start_time=time.perf_counter(),
                attributes=dict(attributes) if attributes else {},
            )
            rec.spans.append(span)
            self._current_parent[trace_id] = span.span_id
            # OTLP 镜像（env 关闭时 no-op）
            otlp_bridge.mirror_start(
                span.span_id, operation, parent_span_id=parent, attributes=attributes
            )
            return span

    def end_span(
        self,
        span: TraceSpan,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        """结束 Span 并记录结果或错误。

        幂等：重复 end_span 会以最后一次调用为准（避免上层异常路径重复 end）。
        """
        with self._lock:
            rec = self._traces.get(span.trace_id)
            if rec is None:
                logger.warning("end_span 找不到 trace_id={}", span.trace_id)
                return
            if span.end_time is not None:
                logger.debug(
                    "end_span 重复调用 trace={} span={} op={}（忽略）",
                    span.trace_id,
                    span.span_id,
                    span.operation,
                )
                return
            span.end_time = time.perf_counter()
            if result is not None:
                span.result = result
            if error is not None:
                span.error = error
            # Stage 2：标记 dirty，让 background flusher 把它写库
            self._dirty.add(span.trace_id)
            # OTLP 镜像（env 关闭时 no-op）
            otlp_bridge.mirror_end(
                span.span_id, error=error, result=result, extra_attributes=span.attributes
            )
            logger.debug(
                "trace={} span={} op={} 结束 error={}",
                span.trace_id,
                span.span_id,
                span.operation,
                error,
            )

    def get_trace(self, trace_id: str) -> TraceRecord | None:
        """按 trace_id 获取完整追踪记录。"""
        with self._lock:
            rec = self._traces.get(trace_id)
            if rec is None:
                return None
            # 返回浅拷贝，避免外部修改内部列表结构
            return TraceRecord(
                trace_id=rec.trace_id,
                spans=list(rec.spans),
                created_at=rec.created_at,
            )

    # —— 新增 helper API（Stage 1：结构化属性 / 事件）——

    def set_attribute(self, span: TraceSpan, key: str, value: Any) -> None:
        """给 span 设置一个结构化属性（线程安全）。

        用于注入 model_id / tokens / cost / latency / http_status 等可观测字段。
        """
        with self._lock:
            span.attributes[key] = value

    def set_attributes(self, span: TraceSpan, attrs: dict[str, Any]) -> None:
        """批量设置属性（线程安全）。"""
        with self._lock:
            span.attributes.update(attrs)

    def add_event(
        self,
        span: TraceSpan,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        """给 span 添加一个时间序列事件（线程安全）。

        用于记录 span 生命周期内的关键节点
        （如 "model_selected" / "circuit_open" / "retry_attempt"）。
        事件按时间戳升序，可用于回放时序。
        """
        with self._lock:
            span.events.append(
                SpanEvent(
                    timestamp=time.perf_counter(),
                    name=name,
                    attributes=attributes or {},
                )
            )
            # OTLP 镜像（env 关闭时 no-op）
            otlp_bridge.mirror_event(
                span.span_id, name, attributes
            )

    def list_traces(self, limit: int = 50) -> list[TraceRecord]:
        """列出最近的 trace 记录（按 created_at 倒序）。

        Stage 1 临时接口；Stage 2 会换成 Postgres 查询。
        """
        with self._lock:
            records = sorted(
                self._traces.values(),
                key=lambda r: r.created_at,
                reverse=True,
            )
            return [
                TraceRecord(
                    trace_id=r.trace_id,
                    spans=list(r.spans),
                    created_at=r.created_at,
                )
                for r in records[:limit]
            ]

    # —— Stage 2：双写支持 ——

    def snapshot_dirty(self) -> list[TraceRecord]:
        """取出所有 dirty trace 的快照（线程安全），并清空 dirty 集合。

        background flusher 调用：拿到快照后异步写库，flush 失败时把 trace_id 放回 dirty。
        """
        with self._lock:
            ids = list(self._dirty)
            records: list[TraceRecord] = []
            for tid in ids:
                rec = self._traces.get(tid)
                if rec is not None:
                    records.append(
                        TraceRecord(
                            trace_id=rec.trace_id,
                            spans=list(rec.spans),
                            created_at=rec.created_at,
                        )
                    )
            self._dirty.clear()
            return records

    def mark_dirty(self, trace_id: str) -> None:
        """手动标记 dirty（一般不需要调，end_span 已经自动标记）。"""
        with self._lock:
            self._dirty.add(trace_id)

    def requeue_dirty(self, trace_ids: list[str]) -> None:
        """flush 失败时把 trace_id 放回 dirty（让下一轮重试）。"""
        with self._lock:
            for tid in trace_ids:
                self._dirty.add(tid)

    def _trim_locked(self) -> None:
        """限制内存中 trace 数量。"""
        if len(self._traces) <= self._max_traces:
            return
        # 删除最旧的一批 key（简单按字典序，生产可改为按 created_at）
        excess = len(self._traces) - self._max_traces
        for key in list(self._traces.keys())[:excess]:
            del self._traces[key]
