"""Streamlit 页面：查看 Milvus 向量库。

提供 3 个能力：
1. 集合统计：总 chunk 数、按文档分组
2. 数据浏览：分页查看所有 chunk 的 text/document_id/chunk_index
3. 召回测试：输入 query → 跑实际 embedding 检索 → 看 top-5 chunk 和 score
"""

from __future__ import annotations

from collections import Counter

import streamlit as st
from pymilvus import Collection, connections

st.set_page_config(page_title="向量库查看", page_icon="🔍", layout="wide")
st.title("🔍 Milvus 向量库查看器")
st.caption("agent_knowledge 集合 · bge-m3 1024 维 · L2 距离")


@st.cache_resource
def _connect() -> Collection:
    connections.connect("default", host="localhost", port="19530")
    col = Collection("agent_knowledge")
    col.load()
    return col


col = _connect()
total = col.num_entities

# ── 统计 ──
st.subheader(f"📊 集合统计 · 总 {total} 个 chunk")

data = col.query(expr="", output_fields=["document_id"], limit=10000)

doc_count = Counter(d.get("document_id", "N/A") for d in data)
st.write(f"涉及文档: **{len(doc_count)}** 个")
for doc_id, cnt in doc_count.most_common():
    st.write(f"  - `doc={doc_id[:8]}...` chunks={cnt}")

st.divider()

# ── 数据浏览 ──
st.subheader("📄 数据浏览")
limit = st.slider("每页条数", 5, 50, 10)
offset = st.number_input("offset（跳过前 N 条）", min_value=0, max_value=max(0, total - 1), value=0)
browse = col.query(
    expr="",
    output_fields=["id", "text", "document_id", "chunk_index"],
    limit=limit,
    offset=offset,
)
for d in browse:
    with st.expander(f"[{d.get('chunk_index', '?')}] {d.get('text', '')[:80]}..."):
        st.markdown(f"**chunk_id**: `{d['id'][:8]}...`")
        st.markdown(f"**document_id**: `{d.get('document_id', 'N/A')[:8]}...`")
        st.markdown(f"**chunk_index**: {d.get('chunk_index', 'N/A')}")
        st.text_area("text", d.get("text", ""), height=150, key=f"t_{d['id']}")

st.divider()

# ── 召回测试 ──
st.subheader("🎯 召回测试（输入 query → 实际向量检索）")
query = st.text_input("Query", placeholder="例如：agent-jojo 用的什么 embedding 模型？")
top_k = st.slider("top_k", 1, 10, 5)

if query:
    with st.spinner("编码 + 检索中..."):
        from app.core.rag.embeddings_ollama import OllamaEmbedding

        emb = OllamaEmbedding(model="bge-m3", base_url="http://localhost:11434/v1")
        vec = emb.embed_query(query)
        hits = col.search(
            data=[vec],
            anns_field="embedding",
            param={"metric_type": "L2", "params": {"nprobe": 10}},
            limit=top_k,
            output_fields=["text", "document_id", "chunk_index"],
        )

    st.success(f"找到 {len(hits[0])} 个命中（按 L2 distance 排序，越小越相关）")
    for rank, hit in enumerate(hits[0]):
        with st.expander(
            f"#{rank + 1} · distance={hit.distance:.3f} · {hit.entity.get('text', '')[:60]}..."
        ):
            st.markdown(f"**distance**: {hit.distance:.3f}（L2，越小越相关）")
            st.markdown(f"**document_id**: `{hit.entity.get('document_id', 'N/A')[:8]}...`")
            st.markdown(f"**chunk_index**: {hit.entity.get('chunk_index', '?')}")
            st.text_area("text", hit.entity.get("text", ""), height=150, key=f"q_{rank}")
