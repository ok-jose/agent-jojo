"""MultiRetriever.add_keyword_document 增量行为单测。

BM25 tokenize 规则：\\w + \\u4e00-\\u9fff+。中文字符串不分词，
所以测试用英文或者以"短"关键词明显匹配的句子。
"""

from __future__ import annotations

import pytest

from app.core.rag.retriever import MultiRetriever


class _FakeEmbed:
    def embed_query(self, text: str) -> list[float]:
        return [0.0] * 4


class _FakeMilvus:
    async def search(self, *args, **kwargs):  # pragma: no cover
        return []


def _make_retriever() -> MultiRetriever:
    return MultiRetriever(
        milvus_client=_FakeMilvus(),
        embedding_model=_FakeEmbed(),
        collection_name="kb",
    )


@pytest.mark.asyncio
async def test_add_keyword_document_is_additive():
    """add_keyword_document 不应清空已有 doc。"""
    r = _make_retriever()
    r.add_keyword_document("c-001", "decorator pattern modifies function behavior")
    r.add_keyword_document("c-002", "fastapi is a python web framework")

    # 两个 doc 都应能通过 keyword search 召回
    r1 = await r.keyword_search("decorator function", top_k=5)
    r2 = await r.keyword_search("fastapi web", top_k=5)
    ids = {h.id for h in r1 + r2}
    assert {"c-001", "c-002"}.issubset(ids), f"expected both ids in {ids}"


@pytest.mark.asyncio
async def test_register_keyword_documents_still_replaces_wholesale():
    """register_keyword_documents 保持原"全量替换"语义（向后兼容）。"""
    r = _make_retriever()
    r.add_keyword_document("old-doc", "alpha beta should be wiped")
    # wholesale replace only "new-doc"
    r.register_keyword_documents({"new-doc": "fresh content"})

    r_old = await r.keyword_search("alpha beta", top_k=5)
    assert all(h.id != "old-doc" for h in r_old)
    r_new = await r.keyword_search("fresh content", top_k=5)
    assert any(h.id == "new-doc" for h in r_new)


@pytest.mark.asyncio
async def test_clear_keyword_documents_wipes_index():
    r = _make_retriever()
    r.add_keyword_document("c-001", "alpha text here")
    r.add_keyword_document("c-002", "beta text here")
    assert len(r._id_to_text) == 2

    r.clear_keyword_documents()
    assert len(r._id_to_text) == 0
    r_kw = await r.keyword_search("text", top_k=5)
    assert r_kw == []


@pytest.mark.asyncio
async def test_add_keyword_document_overwrites_same_id():
    """同 id 二次添加覆盖（语义上和 Milvus upsert 对齐）。"""
    r = _make_retriever()
    r.add_keyword_document("c-001", "first version about python")
    r.add_keyword_document("c-001", "second version about django")
    assert len(r._id_to_text) == 1  # 仍然只有一个 doc
    r_kw = await r.keyword_search("django version", top_k=5)
    assert any(h.id == "c-001" for h in r_kw)
