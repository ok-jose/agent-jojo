# Memory / RAG / 向量数据库 系统笔记

> 用途：把今天（2026-06-14）跟 Mavis 聊天 + chapter8 通读 + agent-jojo 代码对位**所有发散的内容**整理成一份系统化笔记
> 读者：未来的我（二面复习）/ 团队新人 onboarding
> 风格：能讲清楚"为什么这么设计"，不只是"是什么"

---

## 0. 全局视图：一次完整 Agent 调用的"记忆路径"

```
用户输入 → Agent 接收
   ↓
[1. 短期记忆]  Redis 滑动窗口（最近 N 轮）
   ↓
[2. 长期记忆]  Milvus 向量召回（语义相关 top_k）
   ↓
[3. 结构性记忆] MySQL/PostgreSQL（用户画像/事实）
   ↓
[4. 知识库 RAG]  Milvus + BM25 + RRF（专业知识 top_k）
   ↓
[5. 拼成 Prompt] 喂给 LLM
   ↓
LLM 生成回答 → 短期记忆写入 + 长期记忆异步写入
```

**关键认知**：**这 4 块是配合的，不是互斥的**。每一块有明确分工。

---

## 1. 结构性记忆（Structured Memory）

### 1.1 一句话
**把"已知事实"用结构化字段存，精确查询，不是相似度查询。**

### 1.2 例子
```json
{
  "user_id": "u_123",
  "name": "李刚",
  "email": "ligang@example.com",
  "city": "杭州",
  "job_title": "前端工程师",
  "preferences": {
    "communication_style": "直接",
    "language": "zh-CN"
  },
  "key_dates": {
    "joined_at": "2024-04-15"
  },
  "skills": ["React", "TypeScript", "Python"]
}
```

### 1.3 跟长期记忆对比
| 维度 | 结构性记忆 | 长期记忆（向量）|
|------|----------|---------------|
| **存什么** | "已知事实" | "对话片段" |
| **存哪里** | MySQL / PostgreSQL / SQLite | Milvus / Qdrant |
| **怎么查** | 精确字段（SQL WHERE）| 语义相似度（cosine）|
| **schema** | 固定（DDL）| 灵活（JSON metadata）|
| **典型 query** | `SELECT * FROM user_profile WHERE id = 123` | `top_k=5` 向量召回 |
| **量级** | 1-100 条/人 | 1000+ 条/人 |

### 1.4 为什么要拆出来？
**反例**：把"用户叫李刚"塞到长期记忆 → 召回时 LLM 不知道是"李刚"还是"张刚"
**正例**：用 `SELECT name FROM user_profile` 准、快、100% 准确

### 1.5 业内叫法
- **User Profile**（阿里、字节）
- **Fact Memory**（OpenAI 2024 memory 功能）
- **Structured Memory**（学术）

### 1.6 业界真实案例
- **ChatGPT memory**：单独存"用户说过的事实"列表
- **Claude Projects**：项目级 instructions + 知识库
- **Notion AI**：用户属性 + 文档权限 + 短期对话
- **钉钉/飞书智能助手**：用户部门/职位/权限 + 群消息历史

### 1.7 agent-jojo 现状
- **没有结构性记忆**（你 `app/core/memory/` 只有 short_term + long_term）
- **明显的扩展点**（简历可写："在原有 short/long 基础上增加 user profile 层"）

---

## 2. 向量数据库（Milvus）

### 2.1 一句话
**Milvus 存的是"向量 + 原始数据 + 元数据"三件套**。向量用来算相似度，原始数据给 LLM 看，元数据用来过滤。

### 2.2 库内一条数据长啥样
```json
{
  "id": "chunk_abc123",
  "vector": [0.12, -0.34, 0.56, ..., 0.78],   // 1024 维浮点数
  "content": "Python 是一种解释型、面向对象的编程语言...",
  "metadata": {
    "document_id": "python_intro.pdf",
    "chunk_index": 3,
    "source": "技术文档库"
  }
}
```

### 2.3 三件套各管一摊
| 字段 | 是啥 | 干啥用 |
|------|------|-------|
| `vector` | 1024 维浮点数（embedding）| 算相似度（人看不懂、也不需要看）|
| `content` | 原始文本 | 检索出来后给 LLM 拼 prompt |
| `metadata` | 元数据 JSON | 按字段过滤（"只看 python_intro.pdf"）|

### 2.4 检索时实际发生什么
```
1. query = "Python 怎么学"
2. query_vec = bge_m3.embed(query)  → 1024 维向量
3. hits = milvus.search(query_vec, top_k=10)
   内部用 ANN（近似最近邻）算法：HNSW / IVF
4. 返回 top-10 完整记录（向量 + 文本 + 元数据）
5. 把 content 拼到 prompt 给 LLM
```

### 2.5 跟传统数据库对比
| 维度 | MySQL | Elasticsearch | **Milvus** |
|------|-------|---------------|-----------|
| 存什么 | 行+列 | 倒排索引 | **高维向量** + 原始 + 元数据 |
| 怎么查 | `WHERE age > 18` | `keyword: "Python"` | **`vec` 跟 query_vec 距离最近** |
| 适合 | 事务、报表 | 全文搜索 | **语义搜索、相似推荐、RAG** |
| 索引 | B+ 树 | 倒排索引 | HNSW / IVF / ANNOY |
| 100 万条检索 | 毫秒（精确）| 毫秒 | 10 毫秒（近似）|

### 2.6 为什么用 bge-m3？
- **国产开源**（智源）
- **多语言**（中英双语都强）
- **本地跑**（不花钱、可控）
- **1024 维**（主流维度，平衡精度和性能）

---

## 3. 短期记忆（Redis）

### 3.1 一句话
**Redis 存"最近 N 条对话"，滑动窗口 + TTL 自动过期**。

### 3.2 为什么用 Redis 不用 Python dict
| 维度 | Python dict | Redis |
|------|------------|-------|
| **持久化** | 进程重启 = 数据全丢 | 可持久化（AOF/RDB）|
| **跨进程** | 不能 | **可以**（多 Worker 共享）|
| **TTL 自动过期** | 自己写代码 | 天然支持（`EXPIRE 3600`）|
| **容量** | 进程内存 | TB 级 + 分片 |
| **速度** | 纳秒 | 微秒（多一跳网络）|

**不共享 = FastAPI 4 workers = 同用户被路由到不同 Worker = 短期记忆"丢失"**

### 3.3 Redis 短期记忆的典型结构
```redis
# Key 设计
chat:session:user_123:history   # List 类型
chat:session:user_123:meta      # Hash 类型

# 操作
LPUSH chat:session:user_123:history '{"role":"user","content":"你好","ts":1718345678}'
LTRIM chat:session:user_123:history 0 49      # 只保留最近 50 条
EXPIRE chat:session:user_123:history 86400    # 24 小时过期
```

**关键设计**：
- **滑动窗口**（LTRIM 0 49）：永远只保留最近 50 条
- **自动过期**（EXPIRE 86400）：1 天不活跃就清掉
- **按 session_id 隔离**：不同用户不串

### 3.4 agent-jojo 实际用法（manager.py 49 行）
```python
class MemoryManager:
    async def get_context(self, session_id, query):
        # 1. 拿短期（Redis 滑动窗口）
        short_msgs = await self._stm.get_history(session_id)
        # 2. 拿长期（Milvus 向量召回 top_k=5）
        long_items = await self._ltm.recall(query, session_id, top_k=5)
        return MemoryContext(...)
```

### 3.5 短期 vs 长期对比
| | 短期（Redis）| 长期（Milvus）|
|---|------------|--------------|
| **场景** | "刚才聊了啥" | "以前聊过啥" |
| **时间窗** | 最近 1 小时 / 最近 50 轮 | 不限（永久）|
| **量** | < 50 条 | 千-万条 |
| **延迟要求** | **< 10ms** | 100ms 可接受 |
| **不丢的代价** | 当前对话不连贯 | 记不住老用户 |

---

## 4. Redis 持久化：AOF vs RDB

### 4.1 RDB（Redis Database）—— "定时拍照"
- **每隔 N 秒**，把整个内存做快照存到磁盘
- ✅ 文件小（压缩二进制）
- ✅ 恢复快（直接加载）
- ❌ **丢数据多**（最后几分钟可能没存上，挂了就没了）

```conf
# redis.conf
save 900 1     # 900 秒内 1 次写入就存
save 300 10    # 300 秒内 10 次写入就存
save 60 10000  # 60 秒内 10000 次写入就存
```

### 4.2 AOF（Append Only File）—— "逐笔记账"
- **每执行一个写命令**，就追加到日志文件
- ✅ **丢数据少**（最多丢 1 秒，取决于刷盘策略）
- ❌ 文件大（每个写命令都记）
- ❌ 恢复慢（要重放所有命令）

```conf
appendonly yes
appendfsync always     # 每次写都刷盘（最安全，丢 0 条）
appendfsync everysec   # 每秒刷一次（推荐，丢最多 1 秒）
appendfsync no         # 让 OS 自己决定
```

### 4.3 对比
| 维度 | RDB | AOF |
|------|-----|-----|
| 原理 | 定时快照 | 逐条命令追加 |
| 文件大小 | 小（压缩）| 大（明文）|
| 恢复速度 | 快 | 慢 |
| 数据安全 | 可能丢几分钟 | 最多丢 1 秒 |
| 性能影响 | 几乎无 | 轻微 |

### 4.4 实战建议
**短期记忆业务必开 AOF everysec**（不能丢用户的对话历史）

---

## 5. 长期记忆 vs 知识库（都是 Milvus，区别在哪）

### 5.1 一句话
**同一个 Milvus 实例，两个独立 collection，schema 不同、用途不同、检索时机不同**。

### 5.2 对比
| 维度 | 长期记忆 | 知识库 |
|------|---------|--------|
| **存什么** | "我跟你聊过的事" | "世界/公司的知识" |
| **数据来源** | 对话历史自动写入 | 人工上传 PDF/MD |
| **写入时机** | Agent 运行中**实时写** | 上传时**一次性处理** |
| **写入人** | Agent 自己 | 开发者 / 知识库管理员 |
| **生命周期** | 会话级 / 长期 | 知识更新就重建 |
| **典型大小** | 1-100 万条/用户 | 10 万-10 亿条/库 |

### 5.3 agent-jojo 实际代码差异
**长期记忆**（manager.py 49 行）：
- `MemoryManager` 协调 short + long
- `LongTermMemory.recall()` 写（异步）
- `top_k=5`（召回少而精）
- metadata 必有 `session_id`

**知识库**（retriever.py 379 行）：
- `MultiRetriever` + 独立 `collection_name`
- 三种模式：vector / keyword / hybrid（向量+BM25+RRF）
- `top_k=10`（比长期多，因为要喂 LLM）
- metadata 有 `document_id` / `chunk_index`

### 5.4 内容差异
**长期记忆的 content**：
```json
{
  "id": "mem_2026_06_14_001",
  "vector": [...],
  "content": "用户说他在学 Dify，想搭个人 Agent",
  "metadata": {"session_id": "user_123_session_5", "role": "user", "importance": 0.7}
}
```

**知识库的 content**：
```json
{
  "id": "doc_python_tutorial_chunk_3",
  "vector": [...],
  "content": "Python 装饰器是一种函数，用于修改其他函数的行为。",
  "metadata": {"document_id": "python_tutorial.pdf", "chunk_index": 3, "source": "技术文档库"}
}
```

### 5.5 能不能合并到 1 个 collection？
**理论上能，实践上不推荐**（session_id 过滤复杂 / 召回质量差 / 难维护）。**业内都选独立**。

---

## 6. RAG 三大阶段（面试常考）

| 阶段 | 检索方式 | 关键缺陷 |
|------|---------|---------|
| **朴素 RAG** | TF-IDF / BM25 关键词 | 语义不匹配 |
| **高级 RAG** | 稠密向量（Dense Embedding）| 用词差异 |
| **模块化 RAG** | 向量 + MQE + HyDE + 重排序 | 复杂、成本高 |

---

## 7. 高级检索策略

| 策略 | 思想 | 适用场景 |
|------|------|---------|
| **MQE**（多查询扩展）| LLM 生成 N 个等价 query 并行检索 | 模糊查询、专业术语 |
| **HyDE**（假设文档嵌入）| LLM 先写"假设答案"去检索 | 问-答语义鸿沟 |
| **重排序**（Rerank）| 粗排后用 Cross-Encoder 精排 | 召回多 + 精度要求高 |
| **混合检索 + RRF** | 向量 + 关键词 + RRF 融合 | **通用首选**（agent-jojo 用）|

### 7.1 RRF 公式（面试可能问）
```
score(d) = Σ 1 / (k + rank_i(d))    k=60 是经典值
```

### 7.2 怎么选策略
- **MQE**：模糊查询、专业术语
- **HyDE**：问-答语义鸿沟
- **Rerank**：召回多 + 精度高
- **混合 + RRF**：**通用首选**（agent-jojo 默认）

---

## 8. 完整 Memory 公式

```
完整上下文 = 短期记忆（最近 N 轮）    ← Redis
           + 长期记忆（语义相关 top_k）← Milvus
           + 结构性记忆（用户画像）    ← MySQL（agent-jojo 暂未做）
           + 知识库 RAG（专业知识）    ← Milvus + BM25 + RRF
           + 当前用户输入
```

---

## 9. 二面高频问题速答（Memory / RAG 部分）

1. **短期记忆 vs 长期记忆？** 时间窗（Redis）vs 持久化（向量库）
2. **为什么需要 Memory？** LLM 无状态，需要外部存储
3. **长期记忆和知识库区别？** 对话片段 vs 专业文档，独立 collection
4. **RAG 三大阶段？** 朴素（BM25）→ 高级（向量）→ 模块化（混合 + 高级）
5. **MQE 和 HyDE 区别？** MQE 改问法，HyDE 用答案找答案
6. **RRF 怎么算？** `score = Σ 1/(k+rank)`，k=60
7. **Milvus 存什么？** 向量 + 原始 + 元数据
8. **为什么用 Milvus 不用 Qdrant？** 国产、Billion 级、社区活跃（agent-jojo 选 Milvus）
9. **Redis 为什么用 AOF？** 不能丢用户对话，everysec 最多丢 1 秒
10. **结构性记忆是什么？** 用户画像等结构化事实，用 SQL 精确查
11. **chunk 大小怎么选？** 200-1000 字，平衡语义完整性和检索精度
12. **embedding 模型怎么选？** 国产 bge-m3（多语言、本地、1024 维）
13. **Milvus 索引算法？** HNSW / IVF（ANN 近似最近邻）
14. **向量检索为什么快？** ANN 不是精确比，是索引结构导航
15. **RAG 怎么减少幻觉？** 用真实文档"约束"LLM + 引用来源

---

## 10. agent-jojo 现状 + 扩展点

| 模块 | 现状 | 扩展点 |
|------|------|--------|
| 短期记忆 | ✅ Redis 滑动窗口 | 加压缩（早期对话总结）|
| 长期记忆 | ✅ Milvus + Protocol | 加重要性评分 + TTL 清理 |
| 结构性记忆 | ❌ 没做 | **加 user profile 表**（简历亮点）|
| 知识库 RAG | ✅ Milvus + BM25 + RRF | 加 HyDE + Rerank |
| 记忆写入策略 | 异步、不阻塞 | 加批量写入 + 失败重试 |
| 记忆查询 | get_context 合并 | 加"记忆摘要"功能 |

---

## 11. 参考资料

- chapter8 教程：`/Users/jose/work-studio/hello-agents/docs/chapter8/第八章 记忆与检索.md`
- chapter8 英文版：`/Users/jose/work-studio/hello-agents/docs/chapter8/Chapter8-Memory-and-Retrieval.md`
- agent-jojo Memory 代码：`/Users/jose/work-studio/agent-jojo/app/core/memory/`
- agent-jojo RAG 代码：`/Users/jose/work-studio/agent-jojo/app/core/rag/`
- 二面 Cheat Sheet：`/Users/jose/work-studio/agent-jojo/docs/INTERVIEW_CHEATSHEET.md`

