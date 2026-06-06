"""应用配置：基于 pydantic-settings，支持环境变量与 .env 文件。"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
        default=0.95, description="retriever 命中分数阈值（L2 distance：越小越相关，0.9-1.0 适合 bge-m3 1024 维）"
    )
    rag_milvus_collection: str = Field(
        default="agent_knowledge",
        description="Milvus 集合名（与 MILVUS_COLLECTION_NAME 同步）",
    )

    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/agent_db",
        description="SQLAlchemy 异步数据库 URL（推荐 postgresql+asyncpg）",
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
