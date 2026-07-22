"""应用配置：基于 pydantic-settings，支持环境变量与 .env 文件。"""

from functools import lru_cache
from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EvaluatorSettings(BaseSettings):
    """OutputEvaluator 阈值配置。

    环境变量前缀 EVAL_，例：EVAL_PASS_SCORE=80。
    嵌套字段在 pydantic-settings v2 中以 "__" 分隔：EVAL__PASS_SCORE=80。
    """

    model_config = SettingsConfigDict(
        env_prefix="EVAL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = Field(default=True, description="是否启用规则化评估")
    pass_score: int = Field(default=70, ge=0, le=100, description="通过分（≥ 即视为 pass）")
    min_answer_length: int = Field(default=1, ge=0, description="最小答案字符数")
    max_answer_length: int = Field(default=8000, ge=1, description="最大答案字符数")
    max_step_count: int = Field(default=30, ge=1, description="单次执行步骤数上限")
    fallback_failure_score: int = Field(
        default=40, ge=0, le=100, description="触发降级但仍失败时的兜底分（预留）"
    )
    degraded_score: int = Field(
        default=70, ge=0, le=100, description="降级成功时的减分基准（预留）"
    )

    @model_validator(mode="after")
    def _validate_bounds(self) -> "EvaluatorSettings":
        if self.min_answer_length > self.max_answer_length:
            raise ValueError(
                f"min_answer_length ({self.min_answer_length}) 不能大于 "
                f"max_answer_length ({self.max_answer_length})"
            )
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = Field(default="enterprise-ai-agent", description="服务名称")
    app_env: str = Field(default="development", description="运行环境")
    debug: bool = Field(default=False, description="调试模式")
    api_prefix: str = Field(default="/api/v1", description="API 前缀")
    api_key: str = Field(
        default="",
        description="agent-jojo API key（与 OPENAI_API_KEY 无关）"
    )
    api_key_required: bool = Field(
        default=False,
        description="强制鉴权（生产环境开启）"
    )
    rate_limit_enabled: bool = Field(
        default=False,
        description="启用 Redis 限流（生产环境开启）"
    )
    rate_limit_per_window: int = Field(
        default=60,
        description="单窗口内最大请求数"
    )
    rate_limit_window_seconds: int = Field(
        default=60,
        description="窗口大小（默认 60s）"
    )

    # ─── OTLP trace 导出（D4 / Route D）───
    # 留空即不启用；填了 endpoint 自动镜像到 OTLP/HTTP。
    # 配合 Jaeger / Langfuse / Tempo 都行：
    #   Jaeger  all-in-one:  http://localhost:4318
    #   Langfuse:            https://cloud.langfuse.com  + Authorization header
    #   Tempo:               http://localhost:4318
    otel_endpoint: str = Field(
        default="",
        description="OTLP/HTTP base endpoint，空=不导出",
    )
    otel_service_name: str = Field(
        default="agent-jojo",
        description="OTel Resource service.name（Jaeger UI 列）",
    )
    otel_headers: str = Field(
        default="",
        description='OTLP HTTP headers，k1=v1,k2=v2（Langfuse Basic Auth 用）',
    )

    # ─── chat 端点编排模式（D1 step 2 / Route D）───
    # "chat"     = chat.py 原路径（intent + _try_rag_path + 直接 OpenAI）
    # "langgraph" = 走 LangGraphOrchestrator（包 AgentOrchestrator.run）
    # 默认 "chat"：保持向后兼容；验证 langgraph 路径稳了再翻
    chat_default_mode: str = Field(
        default="chat",
        description='chat 端点编排模式：chat | langgraph',
    )

    host: str = Field(default="0.0.0.0", description="监听地址")
    port: int = Field(default=8000, description="监听端口")

    openai_api_key: str = Field(default="", description="OpenAI API Key")
    openai_api_base: str = Field(
        default="https://api.openai.com/v1",
        description="OpenAI 兼容 API Base",
    )
    openai_model: str = Field(default="gpt-4o-mini", description="默认对话模型")

    # 嵌入服务（Protocol 抽象，工厂模式注入：ollama / sentence-transformers 二选一）
    embedding_provider: str = Field(
        default="ollama",
        description="嵌入提供方：ollama（本地 OpenAI 兼容）/ sentence-transformers（直连）",
    )
    embedding_model: str = Field(
        default="bge-m3",
        description="嵌入模型名：ollama 用 bge-m3/nomic-embed-text，st 用 BAAI/bge-*-zh",
    )
    embedding_base_url: str = Field(
        default="http://localhost:11434/v1",
        description="ollama OpenAI 兼容端点；空串时降级到 sentence-transformers",
    )
    embedding_dim: int = Field(
        default=1024,
        description="嵌入向量维度（必须与 Milvus 集合 dim 字段一致）",
    )
    embedding_device: str = Field(
        default="cpu",
        description="sentence-transformers 推理设备：cpu / cuda / mps",
    )

    # RAG 链路开关与参数
    rag_enabled: bool = Field(
        default=True,
        description="chat 是否走 RAG（关闭则回退普通 LLM）",
    )
    rag_top_k_retrieve: int = Field(default=10, description="retriever 召回 top_k")
    rag_top_k_rerank: int = Field(default=5, description="reranker 精排后保留 top_k")
    rag_min_score: float = Field(
        default=0.95,
        description="retriever 命中分数阈值（L2 distance，越小越相关）",
    )
    rag_milvus_collection: str = Field(
        default="agent_knowledge",
        description="Milvus 集合名（与 MILVUS_COLLECTION_NAME 同步）",
    )

    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/agent_db",
        description="SQLAlchemy 异步数据库 URL（推荐 postgresql+asyncpg）",
    )
    trace_database_url: str = Field(
        default="sqlite+aiosqlite:////tmp/agent_jojo_traces.db",
        description=(
            "可观测 trace 专用数据库 URL（Stage 2+）。"
            "默认 file-based SQLite，无需 docker；"
            "生产可改 postgresql+asyncpg://..."
        ),
    )
    redis_url: str = Field(default="redis://localhost:6379/0", description="Redis URL")

    milvus_host: str = Field(default="localhost", description="Milvus 主机")
    milvus_port: int = Field(default=19530, description="Milvus 端口")
    milvus_user: str = Field(default="", description="Milvus 用户名")
    milvus_password: str = Field(default="", description="Milvus 密码")
    milvus_collection_name: str = Field(
        default="agent_knowledge",
        description="默认向量集合名",
    )

    log_level: str = Field(default="INFO", description="日志级别")

    # OutputEvaluator 阈值（嵌套配置）
    # 注意：default_factory=EvaluatorSettings() 会"快照"默认值导致 env 不生效；
    # 用 model_validator(mode="before") 模式让 pydantic 自己从 env 构造嵌套实例。
    evaluator: EvaluatorSettings | None = Field(
        default=None,
        description="OutputEvaluator 阈值集合（env 前缀 EVAL_，嵌套用 __）",
    )

    # AgentOrchestrator 运行时配置（默认值与 orchestrator.py 硬编码一致，避免回归）
    enable_reflection: bool = Field(
        default=False,
        description="是否启用 LLM 反思（开启后单次请求会多一次 LLM 调用）",
    )
    fallback_react_on_plan_failure: bool = Field(
        default=True,
        description="plan_execute 失败时是否自动降级到 ReAct",
    )
    react_max_steps: int = Field(
        default=10,
        ge=1,
        le=50,
        description="ReAct 循环最大步数",
    )
    max_replan_attempts: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Plan-and-Execute 规划失败后最大重规划次数",
    )
    reflection_min_quality: int = Field(
        default=60,
        ge=0,
        le=100,
        description="Reflection 通过分数阈值",
    )

    @model_validator(mode="before")
    @classmethod
    def _init_nested_settings(cls, data: Any) -> Any:
        """从 env 构造嵌套 Settings 实例。

        pydantic-settings v2 对 `default_factory` 的嵌套 Settings **不会**
        自动从环境变量注入；这里用 mode="before" 在主 Settings 校验前
        手动从 env 构造 EvaluatorSettings，使 EVAL__PASS_SCORE 等生效。
        """
        if isinstance(data, dict):
            if data.get("evaluator") is None:
                data["evaluator"] = EvaluatorSettings()
        return data

    @model_validator(mode="after")
    def _ensure_evaluator(self) -> "Settings":
        if self.evaluator is None:
            self.evaluator = EvaluatorSettings()
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
