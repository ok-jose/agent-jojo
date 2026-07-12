"""SQLAlchemy ORM 模型：会话、消息、文档与追踪日志。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    """生成 UTC 时间戳，替代 deprecated 的 datetime.utcnow()。

    使用 datetime.UTC 显式声明，比 datetime.utcnow() 在 3.12+ 上无 deprecation warning。
    """
    return datetime.now(datetime.UTC)


class Base(DeclarativeBase):
    """声明式基类。"""


class Conversation(Base):
    """会话表：一次用户对话线程。"""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=_uuid,
    )
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        onupdate=_utc_now,
    )

    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )


class Message(Base):
    """消息表：会话中的单条消息。"""

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=_uuid,
    )
    conversation_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Document(Base):
    """文档表：上传的原始文档元数据。"""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=_uuid,
    )
    filename: Mapped[str] = mapped_column(String(1024))
    mime_type: Mapped[str | None] = mapped_column(String(256), nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    status: Mapped[str] = mapped_column(String(64), default="pending")
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
    )

    chunks: Mapped[list[DocumentChunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )


class DocumentChunk(Base):
    """文档分块表：用于 RAG 的文本块。"""

    __tablename__ = "document_chunks"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=_uuid,
    )
    document_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("documents.id", ondelete="CASCADE"),
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text)
    vector_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
    )

    document: Mapped[Document] = relationship(back_populates="chunks")


class TraceLog(Base):
    """追踪日志表：持久化关键 Span（可与内存 Tracer 配合）。

    Stage 1 之前的简化版；Stage 2 起被 TraceRecordORM/SpanORM/SpanEventORM 取代。
    保留以兼容老代码。
    """

    __tablename__ = "trace_logs"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=_uuid,
    )
    trace_id: Mapped[str] = mapped_column(String(64), index=True)
    span_id: Mapped[str] = mapped_column(String(64), index=True)
    operation: Mapped[str] = mapped_column(String(256))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
    )


# ---------------------------------------------------------------------------
# Stage 2：可观测 trace 完整 schema（替代简化版 TraceLog）
# ---------------------------------------------------------------------------
class TraceRecordORM(Base):
    """一次完整 trace 的聚合记录。

    设计要点：
    - 一行 = 一次 chat / orchestrator.run 的"主记录"
    - 预聚合 cost / tokens / latency，便于快速查询统计（避免 JOIN spans）
    - status 枚举：success / failed / degraded（plan→react fallback）
    """

    __tablename__ = "trace_records"

    trace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        index=True,
    )
    user_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    agent_name: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="success", index=True)
    total_cost_usd: Mapped[float] = mapped_column(default=0.0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    spans: Mapped[list[SpanORM]] = relationship(
        back_populates="trace",
        cascade="all, delete-orphan",
        order_by="SpanORM.start_time",
    )


class SpanORM(Base):
    """单次操作 Span（含结构化 attributes JSONB）。

    设计要点：
    - attributes 用 JSONB 存所有结构化字段（model_id / tokens / cost_usd 等）
    - parent_span_id 用于构建 span 树（不强制 FK，避免提前 end parent 时序问题）
    - cascade delete：trace 删了 spans 自动删
    """

    __tablename__ = "trace_spans"

    span_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trace_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("trace_records.trace_id", ondelete="CASCADE"),
        index=True,
    )
    parent_span_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    operation: Mapped[str] = mapped_column(String(256), index=True)
    start_time: Mapped[float] = mapped_column(Float)
    end_time: Mapped[float | None] = mapped_column(Float, nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    trace: Mapped[TraceRecordORM] = relationship(back_populates="spans")
    events: Mapped[list[SpanEventORM]] = relationship(
        back_populates="span",
        cascade="all, delete-orphan",
        order_by="SpanEventORM.timestamp",
    )


class SpanEventORM(Base):
    """Span 内部时间序列事件（model_attempt / model_skipped / circuit_open 等）。"""

    __tablename__ = "trace_span_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    span_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("trace_spans.span_id", ondelete="CASCADE"),
        index=True,
    )
    timestamp: Mapped[float] = mapped_column(Float)
    name: Mapped[str] = mapped_column(String(128), index=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    span: Mapped[SpanORM] = relationship(back_populates="events")
