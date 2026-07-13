"""RAG 链路集成测试：upload → retrieve → generate → citation。

不走 FastAPI / 不打真实 Milvus。
用 fake embedding + fake Milvus（内存 dict）打通整条链路，
锁定"上传 → 提问 → 拿引用"的核心契约。

覆盖：
- 词汇向量能让 BM25 + 命中
- hybrid_search 召回所有相关 chunk
- RAGGenerator 生成答案后能正确解析 [N] 引用
- 召回时如果 bm25 索引未注册，hybrid 也只走向量（不报错）
"""

from __future__ import annotations

import pytest

from app.core.rag.generator import RAGGenerator
from app.core.rag.retriever import MultiRetriever


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class _FakeEmbed:
    """简易词向量：长度 4 + 词频做 hash 分桶。"""

    def __init__(self, dim: int = 4):
        self.dim = dim

    def embed_query(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for w in text.split():
            v[hash(w) % self.dim] += 1.0
        return v


class _FakeMilvus:
    """内存 dict 模拟 Milvus 按 cosine 距离召回。"""

    def __init__(self):
        self.store: dict[str, dict] = {}  # id → {vector, text, doc, idx}

    async def search(
        self,
        collection: str,
        query_vector: list[float],
        top_k: int = 10,
        **kwargs,
    ) -> list[dict]:
        # cosine 不严格做归一，距离取 L2
        import math
        scored = []
        for _id, row in self.store.items():
            dist = math.sqrt(
                sum((a - b) ** 2 for a, b in zip(query_vector, row["vector"]))
            )
            scored.append(
                {
                    "id": _id,
                    "text": row["text"],
                    "document_id": row["doc"],
                    "chunk_index": row["idx"],
                    "distance": dist,
                }
            )
        scored.sort(key=lambda x: x["distance"])
        return scored[:top_k]


class _FakeLLM:
    def __init__(self, return_value: str):
        self._rv = return_value

    async def ainvoke(self, messages, **kwargs):
        return self._rv


class _FakeReranker:
    """trivially 保持顺序。"""

    async def rerank(self, query, results, top_k):
        return results[:top_k]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def retriever() -> MultiRetriever:
    """构造一个文档化的 retriever。"""
    embed = _FakeEmbed()
    milvus = _FakeMilvus()
    r = MultiRetriever(
        milvus_client=milvus,
        embedding_model=embed,
        collection_name="kb",
    )
    return r, embed, milvus


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_upload_then_query_produces_citation_chain(retriever):
    """端到端：注册 2 个 chunk，问相关问题，验证返回的 citation.result_id 是真实 chunk id。"""
    r, embed, milvus = retriever

    # 模拟'上传'两个 chunk：
    chunks = [
        ("c-001", "FastAPI is a python web framework", "d-001", 0),
        ("c-002", "decorator pattern modifies function behavior", "d-001", 1),
    ]
    for cid, text, did, idx in chunks:
        # 写入"Milvus"
        milvus.store[cid] = {
            "vector": embed.embed_query(text),
            "text": text,
            "doc": did,
            "idx": idx,
        }
        # 写入 BM25 索引
        r.add_keyword_document(cid, text)

    # 用户问题
    query = "how does FastAPI work"
    results = await r.retrieve(query, top_k=3, mode="hybrid")
    assert len(results) >= 1
    # c-001 应该是 top 命中（向量最近）
    top_ids = [res.id for res in results]
    assert "c-001" in top_ids, f"expected c-001 in {top_ids}"

    # 拿 top_k 喂给 generator
    contexts = results[:2]
    gen = RAGGenerator(
        llm=_FakeLLM("FastAPI 是 Python Web 框架 [1]，很好用。"),
        model_name="m-test",
    )
    resp = await gen.generate(query, contexts, chat_history=[])
    assert "[1]" in resp.answer
    assert len(resp.citations) == 1
    assert resp.citations[0].result_id == "c-001"
    # raw_contexts 留底，方便日后调试
    assert len(resp.raw_contexts) == 2


@pytest.mark.asyncio
async def test_hybrid_search_works_without_bm25_registered(retriever):
    """BM25 索引为空时 hybrid_search 仍然能跑（退化到 vector-only）。"""
    r, embed, milvus = retriever

    cid = "c-only-vec"
    text = "fastapi python async"
    milvus.store[cid] = {
        "vector": embed.embed_query(text),
        "text": text,
        "doc": "d-x",
        "idx": 0,
    }
    # 故意不调 add_keyword_document
    results = await r.retrieve("async python", top_k=3, mode="hybrid")
    assert any(res.id == cid for res in results), "vector path still works"


@pytest.mark.asyncio
async def test_chinese_query_retrieves_chinese_chunk(retriever):
    """中文 query 命中中文 chunk（验证 tokenize + BM25 不会因中文而崩）。"""
    r, embed, milvus = retriever
    cid = "c-zh"
    text = "装饰器 用于 修改 函数 行为"  # 中文用空格分词
    milvus.store[cid] = {
        "vector": embed.embed_query(text),
        "text": text,
        "doc": "d-zh",
        "idx": 0,
    }
    r.add_keyword_document(cid, text)

    results = await r.retrieve("装饰器 函数 行为", top_k=3, mode="hybrid")
    got = [res.id for res in results]
    assert any(res.id == cid for res in results), (
        f"expected zh match {cid!r}, got {got}"
    )


@pytest.mark.asyncio
async def test_reranker_passes_top_k_to_generator():
    """FakeReranker 限制 top_k 后，generator 只看到 top_k 个 chunk。"""
    embed = _FakeEmbed()
    milvus = _FakeMilvus()
    r = MultiRetriever(milvus_client=milvus, embedding_model=embed, collection_name="kb")

    # 上传 5 个 chunk
    chunks = [f"c-{i:03d}" for i in range(5)]
    for cid in chunks:
        text = f"document about topic {cid}"
        milvus.store[cid] = {
            "vector": embed.embed_query(text),
            "text": text,
            "doc": "d-multi",
            "idx": int(cid.split("-")[1]),
        }
        r.add_keyword_document(cid, text)

    results = await r.retrieve("topic", top_k=5, mode="hybrid")
    reranker = _FakeReranker()
    reranked = await reranker.rerank("topic", results, top_k=2)
    assert len(reranked) == 2

    gen = RAGGenerator(
        llm=_FakeLLM("top result is [1]"),
        model_name="m",
    )
    resp = await gen.generate("topic", reranked, chat_history=[])
    assert resp.citations[0].index == 1
