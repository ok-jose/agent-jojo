"""RAGGenerator 引用提取与 prompt 构建单测。

覆盖：
- 默认 system_prompt 含强制 [N] 引用规则
- _build_messages 输出的 context block 含 [1]/[2] 编号
- _extract_citations 解析 [N] 引用并去重 + 越界丢弃
- _extract_citations 对无引用的答案返空 list
- 答案 snippet 长度上限 200
"""

from __future__ import annotations

import pytest

from app.core.rag.generator import RAGGenerator
from app.models.schemas import RetrievalResult


class _FakeLLM:
    """最小 LLM 实现：return_value 直接当 ainvoke 返回。"""

    def __init__(self, return_value):
        self._rv = return_value

    async def ainvoke(self, messages, **kwargs):
        return self._rv


@pytest.fixture
def gen() -> RAGGenerator:
    return RAGGenerator(llm=_FakeLLM("ignored"), model_name="m1")


def test_default_prompt_enforces_citation_marker(gen):
    """默认 system prompt 必须含强制引用规则（v1.1 改进点）。"""
    assert "[N]" in gen._system_prompt or "[1]" in gen._system_prompt
    assert "必须" in gen._system_prompt or "强制" in gen._system_prompt


def test_build_messages_includes_indexed_context(gen):
    """user content 里的 context block 应含 [1]...[N] 编号，与上下文顺序一致。"""
    ctxs = [
        RetrievalResult(id="c-1", content="first chunk", score=0.9),
        RetrievalResult(id="c-2", content="second chunk", score=0.8),
        RetrievalResult(id="c-3", content="third chunk", score=0.7),
    ]
    msgs = gen._build_messages("Q?", ctxs, chat_history=[])
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "user"
    user_content = msgs[1]["content"]
    assert "[1]" in user_content and "[2]" in user_content and "[3]" in user_content
    # 每个编号后面应跟 (id=...) 标识 chunk
    assert "(id=c-1)" in user_content
    # 用户原始问题应在最后
    # 问题应在 user_content 内（未必在最末尾，因为末尾还有引用规则提示）
    assert "## 用户问题\nQ?" in user_content


def test_extract_citations_parses_and_dedupes(gen):
    """[N] 标记解析 + 去重 + 映射到 result id。"""
    ctxs = [
        RetrievalResult(id="chunk-A", content="A " * 50, score=0.9),
        RetrievalResult(id="chunk-B", content="B " * 50, score=0.8),
        RetrievalResult(id="chunk-C", content="C " * 50, score=0.7),
    ]
    answer = "这是答案，引用 [1]，重复 [1] 和另一个 [2]。"
    cit = gen._extract_citations(answer, ctxs)
    # 去重后应只有 [1] 和 [2] 两条
    assert {c.index for c in cit} == {1, 2}
    ids = {c.result_id for c in cit}
    assert ids == {"chunk-A", "chunk-B"}


def test_extract_citations_handles_out_of_range(gen):
    """[N] 越界（超过 context 数量）应被丢弃。"""
    ctxs = [RetrievalResult(id="c1", content="x", score=0.5)]
    answer = "答案 [1] 和越界 [99]"
    cit = gen._extract_citations(answer, ctxs)
    assert len(cit) == 1
    assert cit[0].index == 1


def test_extract_citations_empty_when_no_markers(gen):
    """答案无 [N] 标记时回空 list，不伪造引用。"""
    ctxs = [RetrievalResult(id="c1", content="x", score=0.5)]
    cit = gen._extract_citations("这是普通答案，没有任何标注。", ctxs)
    assert cit == []


def test_extract_citations_snippet_truncated_at_200(gen):
    """Snippet 长度上限 200 + 省略号。"""
    long_text = "词" * 500
    ctxs = [RetrievalResult(id="c1", content=long_text, score=0.5)]
    cit = gen._extract_citations("[1]", ctxs)
    assert len(cit) == 1
    assert len(cit[0].snippet) == 203  # 200 chars + "..."
    assert cit[0].snippet.endswith("...")


@pytest.mark.asyncio
async def test_generate_end_to_end_with_fake_llm():
    """端到端：mock LLM 返回带 [N] 的答案，应拿到 citations。"""
    ctxs = [
        RetrievalResult(id="chunk-X", content="X is here", score=0.9),
        RetrievalResult(id="chunk-Y", content="Y is here", score=0.8),
    ]
    llm = _FakeLLM("X 是个好东西 [1]，Y 也是 [2]。")
    gen = RAGGenerator(llm=llm, model_name="test")
    resp = await gen.generate("Q?", ctxs, chat_history=[])
    # commit footer-to-content：citations 拼到 assistant content 末尾
    assert "X 是个好东西 [1]，Y 也是 [2]" in resp.answer
    assert "📎 **引用**" in resp.answer  # footer 标记存在
    assert "chunk-X" in resp.answer      # source_id 摘要在 footer 中
    assert "chunk-Y" in resp.answer
    assert {c.result_id for c in resp.citations} == {"chunk-X", "chunk-Y"}
    assert resp.model == "test"
    assert len(resp.raw_contexts) == 2
