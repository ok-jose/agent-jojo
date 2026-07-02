# -*- coding: utf-8 -*-
"""API 请求与响应模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.models.enums import MessageRole


class ChatMessage(BaseModel):
    """单条对话消息。"""

    role: str = Field(description="角色：system | user | assistant")
    content: str = Field(description="文本内容")


class ChatRequest(BaseModel):
    """对话请求。"""

    messages: list[ChatMessage] = Field(min_length=1, description="OpenAI 风格消息列表")
    model: str | None = Field(default=None, description="优先使用的模型 ID")
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        le=8192,
        description="单次回复最大 token 数；超过 8192 会被 Pydantic 拒绝，防止单请求撞 TPM 上限",
    )
    conversation_id: str | None = Field(default=None, description="可选会话 ID")
    use_rag: bool = Field(default=False, description="是否走 RAG 检索增强生成")


class ChatResponse(BaseModel):
    """非流式对话响应。"""

    id: str = Field(description="响应 ID")
    model: str = Field(description="实际使用的模型")
    content: str = Field(description="助手回复正文")
    trace_id: str | None = Field(default=None, description="链路追踪 ID")
    usage: dict[str, Any] | None = Field(default=None, description="Token 用量")
    # RAG 字段：仅 RAG 路径触发时填充
    citations: list[Citation] | None = Field(default=None, description="RAG 引用列表（[1][2] 形式）")
    retrieved_chunks: list[RetrievalResult] | None = Field(
        default=None, description="RAG 检索召回的原始 chunk"
    )
    rag_used: bool = Field(default=False, description="本次回答是否走了 RAG 链路")


class DocumentUploadResponse(BaseModel):
    """文档上传响应。"""

    document_id: str
    filename: str
    status: str
    chunk_count: int = 0
    message: str = "ok"


class DocumentInfo(BaseModel):
    """文档列表项。"""

    id: str
    filename: str
    mime_type: str | None = None
    status: str
    created_at: str | None = None


class DocumentUploadRequest(BaseModel):
    """文档上传附加元数据（可选）。"""

    tags: list[str] = Field(default_factory=list)


class Message(BaseModel):
    """对话消息（记忆/RAG 内部使用，含角色枚举）。"""

    role: MessageRole
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryItem(BaseModel):
    """长期记忆召回条目。"""

    id: str
    content: str
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryContext(BaseModel):
    """短期 + 长期记忆合并上下文。"""

    session_id: str
    short_term_messages: list[Message]
    long_term_items: list[MemoryItem]


class RetrievalResult(BaseModel):
    """检索单条结果。"""

    id: str
    content: str
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: str = "vector"


class Citation(BaseModel):
    """答案中的引用标注。"""

    index: int
    result_id: str
    snippet: str


class RAGResponse(BaseModel):
    """RAG 生成结果。"""

    answer: str
    citations: list[Citation] = Field(default_factory=list)
    raw_contexts: list[RetrievalResult] = Field(default_factory=list)
    model: str | None = None


# ---------------------------------------------------------------------------
# 业务 Agent（v0.2.0 Harness Engine）
# ---------------------------------------------------------------------------
class EvaluationReportDTO(BaseModel):
    """OutputEvaluator 报告的对外 DTO（从 dataclass 转 pydantic 便于序列化）。

    Evaluator 的 EvaluationReport 是 @dataclass，没法直接 FastAPI 序列化；
    route 层 .to_dict() 转成 dict，再装进这个模型。
    """

    score: int = Field(ge=0, le=100)
    passed: bool
    hard_failed: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)


class AgentInvokeRequest(BaseModel):
    """业务 Agent 调用请求。"""

    query: str = Field(min_length=1, description="用户查询原文")
    session_id: str | None = Field(default=None, description="可选会话 ID；用于 trace 串联")


class AgentInvokeResponse(BaseModel):
    """业务 Agent 调用响应。

    字段顺序故意按"业务侧先看"的优先级排：answer → intent → success → trace_id ...
    """

    answer: str = Field(description="最终答案文本")
    intent: str = Field(description="业务意图名（HR 的 lookup_position / CS 的 check_order 等）")
    success: bool = Field(description="是否成功产出答案（hard_failed 兜底算 True）")
    trace_id: str = Field(description="链路追踪 ID，可用于在 Tracer 中检索这次调用")
    tools_used: list[str] = Field(default_factory=list, description="本次实际调用的工具名列表")
    evaluation: EvaluationReportDTO | None = Field(default=None, description="OutputEvaluator 8 维打分")
    steps: list[dict[str, Any]] = Field(default_factory=list, description="ReAct 步骤明细（调试验证用）")
    error: str | None = Field(default=None, description="错误信息（成功时为 None）")


class AgentListItem(BaseModel):
    """业务 Agent 元信息列表项。"""

    name: str = Field(description="Agent 注册名，用于 /agents/{name}/invoke")
    display_name: str = Field(description="人类可读名")
    description: str = Field(description="Agent 业务范围一句话")
    tools: list[str] = Field(default_factory=list, description="该 Agent 注册的工具名列表")
    system_prompt_preview: str = Field(description="system_prompt 前 200 字预览（不暴露完整 prompt）")


class AgentListResponse(BaseModel):
    """GET /agents 响应。"""

    agents: list[AgentListItem]
    total: int
