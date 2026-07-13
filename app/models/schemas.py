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
    use_rag: bool | None = Field(
        default=None,
        description=(
            "是否走 RAG 检索增强生成。"
            "  - True: 强制走 RAG\n"
            "  - False: 强制不走（覆盖意图推断）\n"
            "  - None（默认）: 按意图自动推断，文档/知识问答类问题自动走 RAG"
        ),
    )


class ChatResponse(BaseModel):
    """非流式对话响应。"""

    id: str = Field(description="响应 ID")
    model: str = Field(description="实际使用的模型")
    content: str = Field(description="助手回复正文")
    trace_id: str | None = Field(default=None, description="链路追踪 ID")
    usage: dict[str, Any] | None = Field(default=None, description="Token 用量")
    # RAG 字段：仅 RAG 路径触发时填充
    citations: list[Citation] | None = Field(
        default=None, description="RAG 引用列表（[1][2] 形式）"
    )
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
    evaluation: EvaluationReportDTO | None = Field(
        default=None, description="OutputEvaluator 8 维打分"
    )
    steps: list[dict[str, Any]] = Field(
        default_factory=list, description="ReAct 步骤明细（调试验证用）"
    )
    error: str | None = Field(default=None, description="错误信息（成功时为 None）")


class AgentListItem(BaseModel):
    """业务 Agent 元信息列表项。"""

    name: str = Field(description="Agent 注册名，用于 /agents/{name}/invoke")
    display_name: str = Field(description="人类可读名")
    description: str = Field(description="Agent 业务范围一句话")
    tools: list[str] = Field(default_factory=list, description="该 Agent 注册的工具名列表")
    system_prompt_preview: str = Field(
        description="system_prompt 前 200 字预览（不暴露完整 prompt）"
    )


class AgentListResponse(BaseModel):
    """GET /agents 响应。"""

    agents: list[AgentListItem]
    total: int


# ---------------------------------------------------------------------------
# AgentOrchestrator（v0.2.1 编排器 HTTP 暴露）
# ---------------------------------------------------------------------------
class IntentContextDTO(BaseModel):
    """意图识别结果 DTO（与 orchestrator.IntentContext 一一对应）。"""

    intent: str = Field(default="general", description="意图名")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="意图置信度")
    slots: dict[str, Any] = Field(default_factory=dict, description="抽取出的槽位")
    preferred_mode: str | None = Field(
        default=None,
        description="意图指定的编排模式：react | plan_execute | None（不指定则用 request.mode）",
    )
    allowed_tools: list[str] | None = Field(
        default=None,
        description="允许使用的工具子集；None 表示全部可用",
    )


class ReflectionReportDTO(BaseModel):
    """LLM 反思报告 DTO（由 orchestrator.ReflectionReport dataclass 转换）。"""

    quality_score: int = Field(ge=0, le=100, description="整体质量分 0-100")
    is_complete: bool = Field(description="是否回答完整")
    likely_hallucination: bool = Field(description="是否疑似幻觉")
    hallucination_reasons: list[str] = Field(default_factory=list, description="幻觉嫌疑点")
    completeness_notes: str = Field(default="", description="完整性说明")
    suggestions: list[str] = Field(default_factory=list, description="改进建议")
    summary: str = Field(default="", description="反思摘要")
    raw_model_output: str | None = Field(default=None, description="反思模型原始输出")
    parse_error: str | None = Field(default=None, description="解析失败原因")


class OrchestratorInvokeRequest(BaseModel):
    """编排器调用请求。"""

    query: str = Field(min_length=1, description="用户输入")
    session_id: str = Field(description="会话 ID；同 session_id 共享记忆")
    mode: str = Field(
        default="react",
        pattern="^(react|plan_execute)$",
        description="编排模式：react | plan_execute",
    )
    intent: IntentContextDTO | None = Field(
        default=None,
        description="可选的意图上下文（由上游 NLU 注入；缺省时使用 general）",
    )


class OrchestratorInvokeResponse(BaseModel):
    """编排器调用响应。

    字段顺序按"先返回核心结果"排：answer → mode_used → success → trace_id。
    """

    answer: str = Field(description="最终答案文本")
    mode_used: str = Field(description="实际使用的编排模式（plan_execute 降级时为 react）")
    success: bool = Field(description="是否成功产出答案")
    trace_id: str = Field(description="链路追踪 ID")
    intent: IntentContextDTO = Field(description="实际使用的意图上下文")
    steps: list[dict[str, Any]] = Field(
        default_factory=list,
        description="ReAct / Plan-Execute 步骤明细（phase / thought / action / observation）",
    )
    reflection: ReflectionReportDTO | None = Field(
        default=None,
        description="LLM 反思报告（enable_reflection=True 时填充）",
    )
    evaluation: EvaluationReportDTO | None = Field(
        default=None,
        description="OutputEvaluator 8 维打分（始终填充）",
    )
    error: str | None = Field(default=None, description="错误信息（成功时为 None）")
    degraded: bool = Field(
        default=False,
        description="是否经历过模式降级（plan_execute → react）",
    )
    events: list[dict[str, Any]] = Field(
        default_factory=list,
        description="编排器 log_event 流（orchestrator.start / react.begin / evaluation.done …）",
    )


# ---------------------------------------------------------------------------
# Stage 2：可观测 trace DTO（query 接口返回结构）
# ---------------------------------------------------------------------------
class TraceSummaryDTO(BaseModel):
    """trace 列表项（轻量，只含聚合字段）。"""

    trace_id: str
    created_at: str
    agent_name: str | None = None
    status: str
    total_cost_usd: float
    total_tokens: int
    total_latency_ms: int
    error_summary: str | None = None


class SpanEventDTO(BaseModel):
    """Span 内部事件。"""

    name: str
    timestamp: float
    attributes: dict[str, Any] = Field(default_factory=dict)


class SpanDTO(BaseModel):
    """单个 span 的完整信息。"""

    span_id: str
    parent_span_id: str | None = None
    operation: str
    start_time: float
    end_time: float | None = None
    latency_ms: float | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    events: list[SpanEventDTO] = Field(default_factory=list)


class TraceDetailDTO(BaseModel):
    """trace 详情（含完整 span 树）。"""

    trace_id: str
    created_at: str
    agent_name: str | None = None
    status: str
    total_cost_usd: float
    total_tokens: int
    total_latency_ms: int
    error_summary: str | None = None
    spans: list[SpanDTO]


class TraceStatsDTO(BaseModel):
    """trace 聚合统计。"""

    total_traces: int
    status_breakdown: dict[str, int]
    success_rate: float
    total_cost_usd: float
    avg_cost_usd: float
    total_tokens: int
    avg_tokens: int
    model_usage: dict[str, int]
    failure_breakdown: dict[str, int]
