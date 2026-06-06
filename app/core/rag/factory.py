"""嵌入服务工厂：根据配置选 ollama（本地 OpenAI 兼容）或 sentence-transformers（直连库）。

设计：Protocol 抽象 + 工厂注入，调用方只关心 `embed_query(str) -> list[float]`
不关心底层是本地 ollama 还是云端 sentence-transformers Inference API。
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class EmbeddingLike(Protocol):
    """sentence-transformers 兼容的最小接口。"""

    def embed_query(self, text: str) -> list[float]: ...


def build_embedding() -> EmbeddingLike:
    """根据 settings 配置构造嵌入服务实例。

    - `embedding_provider=ollama` + `embedding_base_url` 非空 → 走 ollama OpenAI 兼容端点
    - 其他情况 → fallback 到 sentence-transformers 库直连
    """
    from app.config import get_settings

    settings = get_settings()
    provider = (settings.embedding_provider or "").lower().strip()

    if provider == "ollama" and settings.embedding_base_url:
        from app.core.rag.embeddings_ollama import OllamaEmbedding

        return OllamaEmbedding(
            model=settings.embedding_model,
            base_url=settings.embedding_base_url,
        )

    # Fallback: sentence-transformers 库直连（无 ollama 时走这条）
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise RuntimeError(
            "未配置 ollama 且未安装 sentence-transformers，请二选一"
        ) from exc

    kwargs: dict[str, Any] = {}
    if settings.embedding_device:
        kwargs["device"] = settings.embedding_device
    return SentenceTransformer(settings.embedding_model, **kwargs)
