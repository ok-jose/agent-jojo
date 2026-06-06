"""Streamlit Web UI — 对接 FastAPI 后端 API，含 RAG 知识库问答可视化。"""
import json
import os

import httpx
import streamlit as st

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000/api/v1")

st.set_page_config(page_title="AI Agent", page_icon="🤖", layout="wide")

# ---------------------------------------------------------------------------
# 会话状态初始化
# ---------------------------------------------------------------------------
if "messages" not in st.session_state:
    st.session_state.messages = []  # [{"role": "user"/"assistant", "content": ...}]
if "rag_mode" not in st.session_state:
    st.session_state.rag_mode = True  # 默认开 RAG（演示场景默认走知识库）


def _render_rag_meta(meta: dict) -> None:
    """渲染 RAG 答案的引用 + 召回 chunk 列表。"""
    citations = meta.get("citations") or []
    chunks = meta.get("retrieved_chunks") or []

    if citations:
        with st.expander(f"📎 引用来源（{len(citations)} 条）", expanded=False):
            for c in citations:
                idx = c.get("index", "?")
                rid = c.get("result_id", "?")
                snippet = c.get("snippet", "")
                st.markdown(f"**[{idx}]** `{rid}`  \n> {snippet}")
                st.divider()

    if chunks:
        with st.expander(f"📂 召回 chunk（{len(chunks)} 条）", expanded=False):
            for i, c in enumerate(chunks, 1):
                cid = c.get("id", "?")
                score = c.get("score", 0)
                source = c.get("source", "?")
                content = c.get("content", "")
                st.markdown(
                    f"**#{i}** `{cid}` · score={score:.3f} · source={source}"
                )
                snippet = content[:500] + ("..." if len(content) > 500 else "")
                st.caption(snippet)
                st.divider()

# ---------------------------------------------------------------------------
# 侧边栏：文档管理 + RAG 模式 + 系统状态
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("📚 文档管理")

    # 文档上传
    uploaded_file = st.file_uploader(
        "上传文档",
        type=["pdf", "txt", "md", "docx", "csv"],
    )
    if uploaded_file and st.button("上传", key="upload_btn"):
        with st.spinner("上传并解析中..."):
            try:
                resp = httpx.post(
                    f"{API_BASE}/documents/upload",
                    files={"file": (uploaded_file.name, uploaded_file, uploaded_file.type)},
                    timeout=120,
                )
                resp.raise_for_status()
                data = resp.json()
                milvus_marker = (
                    "✅ Milvus" if "已写入 Milvus" in data.get("message", "")
                    else "⏳ PG only"
                )
                st.success(
                    f"✅ {data['filename']} — {data['chunk_count']} 个分块 · {milvus_marker}"
                )
            except httpx.HTTPStatusError as e:
                st.error(f"上传失败: {e.response.text}")
            except Exception as e:
                st.error(f"连接失败: {e}")

    # 文档列表（带 Milvus 状态显示）
    if st.button("刷新文档列表"):
        with st.spinner("加载中..."):
            try:
                resp = httpx.get(f"{API_BASE}/documents", timeout=10)
                resp.raise_for_status()
                docs = resp.json()
                if not docs:
                    st.info("暂无文档")
                else:
                    for doc in docs:
                        st.markdown(
                            f"- **{doc['filename']}**  \n"
                            f"  状态: `{doc['status']}`  "
                            f"时间: `{doc.get('created_at', '-')}`"
                        )
            except Exception as e:
                st.error(f"获取文档列表失败: {e}")

    st.divider()

    # RAG 模式 toggle
    st.header("⚙️ 对话模式")
    st.session_state.rag_mode = st.toggle(
        "RAG 知识库问答",
        value=st.session_state.rag_mode,
        help="开启：检索知识库后带引用回答。关闭：直接 LLM 对话。",
    )
    if st.session_state.rag_mode:
        st.caption("✅ 检索知识库 → 引用 [1][2] 回答")
    else:
        st.caption("💬 直接 LLM 对话（无 RAG）")

    st.divider()

    # 健康检查
    if st.button("检查服务状态"):
        try:
            resp = httpx.get(f"{API_BASE}/health/ready", timeout=5)
            resp.raise_for_status()
            data = resp.json()
            if data.get("status") == "ready":
                st.success(f"✅ 服务就绪 (DB: {data.get('database', '-')})")
            else:
                st.warning(f"⚠️ 服务降级 (DB: {data.get('database', '-')})")
        except Exception:
            st.error("❌ 服务不可达")

    st.divider()

    # 新对话
    if st.button("🗑️ 清空对话"):
        st.session_state.messages = []
        st.rerun()


# ---------------------------------------------------------------------------
# 主区域：对话（支持 RAG / 流式切换）
# ---------------------------------------------------------------------------
st.title("🤖 AI Agent")

# 展示历史消息
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        # 助手消息带 RAG 元数据时，一并展示
        if msg["role"] == "assistant":
            meta = msg.get("rag_meta")
            if meta and meta.get("rag_used"):
                _render_rag_meta(meta)


# 用户输入
if prompt := st.chat_input("输入消息..."):
    # 显示用户消息
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    api_messages = [{"role": m["role"], "content": m["content"]} for m in st.session_state.messages]

    with st.chat_message("assistant"):
        response_placeholder = st.empty()
        full_content = ""
        rag_meta: dict | None = None

        try:
            if st.session_state.rag_mode:
                # ─── RAG 模式：非流式，调 /chat，答案带引用 ───
                resp = httpx.post(
                    f"{API_BASE}/chat",
                    json={"messages": api_messages, "use_rag": True},
                    timeout=httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0),
                )
                resp.raise_for_status()
                data = resp.json()
                full_content = data.get("content", "")
                rag_meta = {
                    "rag_used": data.get("rag_used", False),
                    "citations": data.get("citations"),
                    "retrieved_chunks": data.get("retrieved_chunks"),
                }
                # 答案带 RAG 标识
                if rag_meta["rag_used"]:
                    full_content = f"📚 **RAG 命中** · {full_content}"
                else:
                    full_content = f"💬 **未命中知识库，fallback 普通对话** · {full_content}"
                response_placeholder.markdown(full_content)
            else:
                # ─── 普通模式：流式，调 /chat/stream ───
                with httpx.stream(
                    "POST",
                    f"{API_BASE}/chat/stream",
                    json={"messages": api_messages},
                    timeout=httpx.Timeout(connect=10.0, read=300.0, write=10.0, pool=10.0),
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        payload = json.loads(line[6:])
                        if "error" in payload:
                            full_content += f"\n\n❌ 错误: {payload['error']}"
                            break
                        if payload.get("done"):
                            break
                        if "content" in payload:
                            full_content += payload["content"]
                            response_placeholder.markdown(full_content + "▌")
                    response_placeholder.markdown(full_content)

            # RAG 答案下展示引用 + 召回 chunk
            if rag_meta and rag_meta.get("rag_used"):
                _render_rag_meta(rag_meta)
        except httpx.HTTPStatusError as e:
            full_content = f"❌ 请求失败: {e.response.text}"
            response_placeholder.markdown(full_content)
        except Exception as e:
            full_content = f"❌ 连接失败: {e}"
            response_placeholder.markdown(full_content)

    st.session_state.messages.append(
        {
            "role": "assistant",
            "content": full_content,
            "rag_meta": rag_meta,
        }
    )
