# RAG Chat 路径设计（v1.1）

> agent-jojo 可观测 / RAG 子系统 — RAG 全链路接入 chat API 的设计说明。
>
> 对应代码 commit: `7c21bc0..3bf0002`（6 个 commit）。
> 完成时间：2026-07-13。

## 1. 一句话

把 RAG 从"链路就绪但路由不接"升级为"上传文档 → 任意问 → 拿到带 `[N]` 引用 + snippet 的回答"。

## 2. 决策流：是否走 RAG

```
                ┌─ client.use_rag=True   → 强制走
                │
client.use_rag ─┼─ client.use_rag=False  → 强制不走
                │
                └─ client.use_rag=None   → 意图自动门：
                                              intent='文档' 且 conf>0.45  → 试
                                              intent='问答' sub='知识问答' 且 conf>0.55  → 试
                                              其它 → 不试
```

入口函数：`app/api/routes/chat.py::_should_use_rag(payload, intent)`

`None` 给客户端一个"省心"的默认行为：有上传文档时，doc 类问题自动检索；纯闲聊不浪费检索。

## 3. 数据通路

```
[client]
   │ POST /chat
   ▼
[chat.py::chat]
   │ 1. intent recognize
   │ 2. _should_use_rag() 决策
   │
   │ ─── RAG 路径 ───────────────────────────────
   ▼
[_try_rag_path]
   │ 1. retriever.retrieve(query, top_k=10, mode='hybrid')
   │    ├─ vector_search (Milvus cosine + embedding.embed_query)
   │    └─ keyword_search (_BM25Index tokenize + Okapi BM25)
   │    ├─ hybrid RRF fuse
   │ 1.5 min_score 阈值 (settings.rag_min_score) ← 召回 < 阈值 → fallback
   │ 2. reranker.rerank(query, results, top_k=4)
   │ 3. generator.generate(query, contexts, history)
   │    ├─ _build_messages: 强 [N] 引用 prompt + 编号 context block
   │    ├─ llm.ainvoke(messages)
   │    └─ _extract_citations: 解析 [N] → Citation(index, result_id, snippet<200)
   │
   ▼
[ChatResponse]
   ├─ content:        答案正文（含 [N]）
   ├─ citations:      list[Citation]（UI 上点击可跳源 chunk）
   ├─ retrieved_chunks: list[RetrievalResult]（召回原始日志，可调试）
   └─ rag_used:       bool
```

## 4. 上传链路

`POST /documents/upload` → ETL → Document（PG） → DocumentChunk（PG） → Milvus + BM25

关键 commit (`cdf9dc3`)：

- **`milvus.insert` → `milvus.upsert`**（commit `2f4fa64`）：幂等写
- **每条 chunk 调用 `retriever.add_keyword_document`**（增量，不清空旧索引）
- **`doc.status` 按 embedding 真实结果走**：
  - `ready` — embedding + BM25 都已就绪
  - `embedding_failed` — 任何环节失败，不误导用户以为能召回

`add_keyword_document` vs `register_keyword_documents`：
- 前者：**增量**，适合上传路由每写一个 chunk 调一次
- 后者：**wholesale 替换**，适合启动时 / 全量重建

两个 API 并存，文档化其语义差异。

## 5. 引用规范

Prompt 强制规则（commit `92f4add`）：

> 【强制引用规则】回答引用上下文任何信息时，**必须**紧跟 `[N]` 编号（N 从 1 开始）

`_build_messages` 把 contexts 编号成 `[1] (id=xxx)\nchunk text`、`[2] (id=yyy)\n...`。

`_extract_citations` 解析：
- regex `\[(\d+)\]` → 整数
- 去重
- 越界（超 contexts 长度）→ 丢弃
- snippet 截断 200 字 + `...`
- 不伪造引用：答案里没 `[N]` 就返回空 list

## 6. 测试矩阵

| 用例文件 | 覆盖点 |
|---|---|
| `test_milvus_upsert.py` | upsert 列序、自动 id、长度校验、幂等契约 |
| `test_retriever_bm25_incremental.py` | add vs register 语义差异、clear 行为、同 id 覆盖 |
| `test_should_use_rag.py` | 6 决策分支（含边界） |
| `test_rag_generator.py` | prompt 包含强制规则、build_messages 编号、抽取去重/越界/snippet |
| `test_rag_chain_integration.py` | 端到端：上传 → 检索 → 重排 → 生成 → 引用 |

5 个测试文件、27 个新用例，全部 PASS，181 passed 总数。

## 7. 兼容性 / 回滚

- **客户端兼容**：`use_rag: bool | None = None` 是向后兼容的：
  - 旧客户端传 `true/false` → 行为完全不变
  - 新客户端不传 / 传 `null` → 走意图自动门
- **撤回方案**：commit `7c21bc0` 可 revert；如果客户端不希望自动门，可显式 `use_rag: false`。

## 8. 不在本次 scope 内

明确**不**做的事（避免 scope creep）：

- 不引入异步重试 / 分布式锁（上传链路一次性 sequential 即可）
- 不改 settings 默认值（保持 `rag_min_score=0.3`、`rag_top_k_retrieve=10`、`rag_top_k_rerank=4`）
- 不接 OTLP trace 导出（commit `e25b3ef` 已把 trace 落 PG，留给 v2.0）
- 不做 Streaming 引用（v2.0 WebSocket 双工流时再处理）

## 9. 跟以前的设计决策的差异

| 决策点 | v1.0 状态 | v1.1 改进 |
|---|---|---|
| RAG 触发条件 | 仅 `use_rag=True` 显式 | 加意图自动门（None=推断） |
| 上传状态 | 永远 `ready` | 按 embedding 真实结果（`ready` / `embedding_failed`） |
| 上传幂等 | `insert` 主键冲突会崩 | `upsert` 幂等覆盖 |
| BM25 索引 | 上传后从不调用 | 增量 `add_keyword_document` |
| 答案引用 | prompt 软提示 | prompt 强约束 + 抽取逻辑可观测 |

