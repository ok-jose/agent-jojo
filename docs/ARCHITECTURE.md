# agent-jojo 系统架构（ARCHITECTURE.md）

> 编写时间：2026-06-05
> 编写者：coder
> 对应版本：`enterprise-ai-agent` v0.1.0（FastAPI + LangChain/LangGraph + 多模型路由）
> 配套文档：[README.md](../README.md) · [ai_model_routing_design.md](./ai_model_routing_design.md) · [v1_health_check.md](./v1_health_check.md)

本文档从**系统总览 → 模块依赖 → 请求时序 → 路由决策 → 数据流 → 部署拓扑** 6 个视角描述 agent-jojo 的架构。每个视图都配 Mermaid 图 + 50-100 字"图说"，目的是让架构师/技术负责人 30 秒内建立心智模型，5 分钟内能进入代码。

---

## 0. 文档使用说明

- **图的颜色编码**（所有 Mermaid 图统一）：
  - 客户端层：浅色
  - API 网关层：浅蓝
  - 业务层（Agent / RAG / Intent）：中绿
  - 基础设施层（LLM / DB / Cache / VectorDB / Trace）：浅橘
  - 外部依赖（OpenAI / S3 兼容 / Milvus 内部组件）：灰色
- **代码引用约定**：`app/api/routes/chat.py:85` 表示 `chat.py` 第 85 行；模块路径以仓库根目录为起点。
- **"现状 vs 规划"**：本架构图反映**当前代码**的实际拓扑，与 `v1_health_check.md` 中识别的"断头"问题（如 RAG 未接 chat API、向量未回写）保持一致；这些断头用虚线或注释标出，便于后续 PR 跟进。

---

## 1. 系统总览（System Overview）

### 1.1 3 层架构图

```mermaid
graph TB
    subgraph CLIENT["客户端层 (Client)"]
        WEB["Streamlit Web UI<br/>(web.py)"]
        SDK["外部 SDK / cURL / Swagger"]
    end

    subgraph GATEWAY["接入层 (app/api/routes)"]
        CHAT["POST /chat<br/>(非流式)"]
        STREAM["POST /chat/stream<br/>(SSE 流式)"]
        DOC["POST /documents/upload<br/>GET /documents"]
        HEALTH["GET /health<br/>GET /health/ready"]
    end

    subgraph CORE["业务层 (app/core)"]
        INTENT["IntentRecognizer<br/>(app/core/intent/recognizer.py)"]
        AGENT["AgentOrchestrator<br/>(plan_execute / react)"]
        RAG["RAG 管道<br/>(retriever + reranker + generator)"]
        MEM["Memory (短/长期)"]
        TOOLS["ToolRegistry + 内置工具<br/>(calculator / db / search)"]
    end

    subgraph INFRA["基础设施层 (app/infrastructure)"]
        ROUTER["ModelRouter<br/>(优先级 + 加权 + 熔断)"]
        CB["CircuitBreaker<br/>(3 态熔断)"]
        DB["PostgreSQL<br/>(SQLAlchemy async)"]
        CACHE["Redis<br/>(KV + 语义缓存)"]
        VDB["Milvus<br/>(向量 + 元数据)"]
        TRACE["Tracer<br/>(内存 Span 树)"]
    end

    subgraph EXT["外部服务 (External)"]
        OPENAI["OpenAI 兼容 API<br/>(GPT-4o-mini 等)"]
        EMBED["Embedding Service<br/>(sentence-transformers)"]
    end

    WEB --> CHAT
    WEB --> STREAM
    SDK --> CHAT
    SDK --> STREAM
    SDK --> DOC
    SDK --> HEALTH

    CHAT --> INTENT
    CHAT --> ROUTER
    STREAM -. 临时直连 OpenAI .-> OPENAI
    DOC --> ETL_PIPE[ETL Pipeline<br/>parser → chunker]
    HEALTH --> DB

    INTENT --> ROUTER
    AGENT --> ROUTER
    AGENT --> TOOLS
    AGENT --> MEM
    AGENT --> TRACE
    RAG --> VDB
    RAG --> EMBED
    RAG --> ROUTER

    ROUTER --> CB
    CB --> OPENAI
    ROUTER --> TRACE
    ETL_PIPE --> DB
    ETL_PIPE -. "未回写<br/>(vector_id=None)" .-> VDB
```

### 1.2 图说

3 层架构是经典的"接入 → 业务 → 基础设施"分层：**客户端层**只关心 HTTP/SSE 协议（Streamlit 演示页 + Swagger），**接入层**做协议转换与生命周期管理（FastAPI lifespan 在 `app/main.py:14-23` 初始化 SQLAlchemy 异步引擎），**业务层**负责意图、Agent、RAG、记忆等"领域能力"，**基础设施层**对外屏蔽 LLM 路由、向量库、缓存、追踪的细节。**Trade-off**：分层越清晰，单测和替换越容易（`circuit_breaker` 单独可测、`ModelRouter` 单独可换）；代价是跨层调用要绕一圈（如 RAG 检索要走 Core → Infra → Milvus，而不是 Core 直接调 SDK）。注意 `chat.py` 暂未接 `AgentOrchestrator` 与 RAG，目前是**直达 LLM**——这是有意识的"骨架先跑通"策略，待编排器接上后即可升级为完整 Agent。

---

## 2. 核心模块依赖图（Module Dependency）

### 2.1 关键模块依赖

```mermaid
graph LR
    %% API 层
    CHAT_ROUTE["api/routes/chat.py"]
    DOC_ROUTE["api/routes/document.py"]
    HEALTH_ROUTE["api/routes/health.py"]

    %% Schemas
    SCHEMAS["models/schemas.py<br/>(ChatRequest/Response,<br/>RetrievalResult, RAGResponse)"]
    ENUMS["models/enums.py<br/>(AgentMode, RetrievalMode,<br/>MessageRole, TaskStatus)"]

    %% 业务核心
    INTENT["core/intent/recognizer.py<br/>IntentRecognizer"]
    ORCH["core/agent/orchestrator.py<br/>(含 Protocol 依赖倒置)"]
    REACT["core/agent/react_agent.py"]
    PLANNER["core/agent/planner.py"]
    REFLECT["core/agent/reflection.py"]
    RAG_GEN["core/rag/generator.py"]
    RAG_RANK["core/rag/reranker.py"]
    RAG_RETR["core/rag/retriever.py<br/>(向量 + BM25 + RRF)"]
    MEM_ST["core/memory/short_term.py"]
    MEM_LT["core/memory/long_term.py"]
    TOOLS_REG["core/tools/registry.py"]
    TOOLS_RT["core/tools/router.py"]

    %% 基础设施
    MR["infrastructure/llm/model_router.py<br/>ModelRouter + LLMResponse"]
    CB["infrastructure/llm/circuit_breaker.py<br/>3 态熔断器"]
    MR_TYPES["infrastructure/llm/types.py<br/>ModelProvider"]
    REDIS["infrastructure/cache/redis_cache.py"]
    MILVUS["infrastructure/vectordb/milvus_client.py"]
    PG["infrastructure/database/session.py<br/>+ models.py"]
    TRACER["infrastructure/trace/tracer.py<br/>Span + TraceRecord"]
    ETL["etl/pipeline.py<br/>(parser + chunker)"]

    CHAT_ROUTE --> INTENT
    CHAT_ROUTE --> MR
    CHAT_ROUTE --> TRACER
    CHAT_ROUTE --> SCHEMAS

    DOC_ROUTE --> ETL
    DOC_ROUTE --> PG
    DOC_ROUTE --> SCHEMAS

    HEALTH_ROUTE --> PG

    ORCH --> REACT
    ORCH --> PLANNER
    ORCH --> REFLECT
    ORCH -. "Protocol 接口<br/>(依赖倒置)" .-> MR
    ORCH -. "Protocol" .-> MEM_ST
    ORCH -. "Protocol" .-> TOOLS_REG
    ORCH -. "Protocol" .-> TRACER

    RAG_RETR --> MILVUS
    RAG_RANK --> RAG_RETR
    RAG_GEN --> RAG_RANK
    RAG_GEN --> MR

    MEM_ST --> REDIS
    MEM_LT --> MILVUS

    TOOLS_RT --> TOOLS_REG
    TOOLS_REG --> REACT

    MR --> CB
    MR --> MR_TYPES

    TRACER --> PG
```

### 2.2 图说

依赖图按 **"API 入口 → 业务核心 → 基础设施"** 自顶向下流动，**没有循环依赖**——这是项目的硬约束（`app/core/agent/orchestrator.py:26-83` 通过 5 个 `Protocol` 把 `ModelRouter`/`Memory`/`Tracer`/`ToolRegistry` 全部依赖倒置，让业务层不直接 import 基础设施的具体实现）。**Trade-off**：依赖倒置带来单测方便（mock 协议即可），但 `chat.py` 目前没用 `Orchestrator`、直接 new `ModelRouter` 单例，意味着**当前热路径绕过了完整的 Agent 编排**——这是为快速演示做的妥协，正式接入时要切换到 `Orchestrator.run()`。所有 Pydantic 模型集中在 `models/schemas.py` 与 `enums.py`，是"边界层"的强类型契约，前后端都靠它对齐。

---

## 3. 请求时序图（Request Sequence）

### 3.1 `/chat` 端到端时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户(Streamlit/SDK)
    participant API as FastAPI<br/>(chat.py)
    participant T as Tracer<br/>(tracer.py)
    participant IR as IntentRecognizer
    participant MR as ModelRouter
    participant CB as CircuitBreaker<br/>(每个 model_id 一份)
    participant OAI as OpenAI 兼容 API
    participant PG as PostgreSQL<br/>(可选,未启用)

    U->>API: POST /api/v1/chat {messages, model, ...}
    API->>T: start_trace(trace_id, "chat")
    Note over API,T: 入口开启根 Span,<br/>TraceRecord 落内存

    API->>IR: recognize(user_text)
    IR-->>API: IntentResult{intent, conf, sub, slots}
    alt 置信度 < 0.55
        API->>IR: clarify(query, intent)
        IR-->>API: 澄清提示语
        API->>API: 追加 system 消息<br/>引导用户补全
    end

    API->>MR: chat(messages, model_preference, T, max_tokens)
    MR->>MR: _select_candidates(preference)<br/>优先级排序 + 同级加权随机
    loop 候选模型(按顺序)
        MR->>CB: breaker.call(_try_model, ...)
        alt CircuitState.CLOSED
            CB->>OAI: chat.completions.create(<br/>双星号 params)
            Note right of CB: tenacity 1s/2s/4s<br/>最多 3 次指数退避
            OAI-->>CB: ChatCompletion
            CB-->>MR: LLMResponse
            MR-->>API: LLMResponse{content, model_id, usage}
        else CircuitState.OPEN
            CB-->>MR: RuntimeError "熔断器 OPEN"
            MR->>MR: 记录失败,尝试下一个候选
        else CircuitState.HALF_OPEN
            CB->>OAI: 试探调用(限流 half_open_max)
            OAI-->>CB: 成功 → 关闭 / 失败 → 重开
        end
    end

    alt 所有候选都失败
        MR-->>API: RuntimeError "所有候选模型均不可用"
        API->>T: end_span(span, error=str(exc))
        API-->>U: 500 对话失败
    else 至少一个成功
        API->>T: end_span(span, result={model, usage})
        API-->>U: 200 ChatResponse{content, model, trace_id, usage}
    end

    Note over T,PG: ⚠️ Trace 持久化到 PG<br/>尚未实现,目前仅内存
```

### 3.2 图说

时序图展示了一个 `/chat` 请求的完整生命周期：**trace 起 → 意图识别 → 候选排序 → 熔断探测 → LLM 调用 → trace 收尾**。关键设计：(1) **`Tracer` 在最外层**包住整个请求，每个 Span 可作为后续性能/可观测性的锚点；(2) **熔断器在 Router 内层**做"快失败"，避免每次都打到坏模型；(3) **tenacity 重试在外层**先于熔断，给 429/5xx 一次缓冲。**Trade-off**：把"trace 内存存储"放在请求路径上是低延迟的，但 `max_traces=5000` 的内存上限意味着高 QPS 下老 trace 会被裁掉——需要把 `TraceLog` 表（`models.py:132-150`）真正落库，或导出到 OTLP/Jaeger，这块目前是"留白"。

---

## 4. 多模型路由决策流程（Model Router Decision Flow）

### 4.1 决策流程

```mermaid
flowchart TD
    START([chat 入口]) --> PREF{用户指定<br/>model_preference?}

    PREF -- "是" --> EXACT{候选中存在<br/>该 model_id?}
    EXACT -- "是" --> USE_PREF[仅该模型<br/>作为唯一候选]
    EXACT -- "否" --> FALLBACK_PREF[忽略 preference,<br/>走默认优先级排序]
    USE_PREF --> CAND_OK[得到候选列表]

    PREF -- "否" --> PRIO[按 priority 升序分组]
    PRIO --> GROUP[同优先级内<br/>按权重指数采样<br/>random^（1/weight）]
    GROUP --> CAND_OK

    CAND_OK --> LOOP{遍历候选}

    LOOP --> CB{CircuitBreaker<br/>状态?}

    CB -- "CLOSED" --> TRY[调用 _try_model<br/>+ tenacity 3 次重试]
    TRY --> SUCC{成功?}
    SUCC -- "是" --> DONE[返回 LLMResponse]
    SUCC -- "否 429/5xx/timeout" --> RECORD_FAIL[熔断器 +1 失败]
    RECORD_FAIL --> NEXT{是否最后一个<br/>候选?}
    NEXT -- "否" --> LOOP
    NEXT -- "是" --> ALL_FAIL[RuntimeError:<br/>所有候选不可用]

    CB -- "OPEN" --> WAIT{距上次失败<br/>>= recovery_timeout?}
    WAIT -- "否" --> SKIP[RuntimeError:<br/>拒绝调用,跳过]
    SKIP --> NEXT
    WAIT -- "是" --> HALF[切到 HALF_OPEN]
    HALF --> HALF_GATE{half_open_attempts<br/>&lt; half_open_max?}
    HALF_GATE -- "否" --> SKIP
    HALF_GATE -- "是" --> TRY

    CB -- "HALF_OPEN" --> HALF_GATE

    %% 失败计数规则
    subgraph TRIP[失败累计规则]
        F1[Closed 状态: failure_count++]
        F2{failure_count >=<br/>failure_threshold?}
        F2 -- "是" --> F3[状态切到 OPEN<br/>记 _last_failure_time]
        F2 -- "否" --> LOOP
    end

    RECORD_FAIL -.-> F1

    style DONE fill:#90EE90
    style ALL_FAIL fill:#FFB6C1
    style SKIP fill:#FFE4B5
    style HALF fill:#E0FFFF
```

### 4.2 图说

路由决策分**两阶段**：先**候选排序**（用户偏好 > 优先级分组 > 同级加权随机，权重越大被排到前面的概率越高），再**逐个探测**（每个候选套一个 3 态熔断器）。**优先级分组**保证高优先级模型（如国产 Coding Plan）被优先耗尽，**同优先级加权随机**做负载均衡；**熔断器**用 `failure_threshold`/`recovery_timeout`/`half_open_max` 三个旋钮控制灵敏度（见 `circuit_breaker.py:32-42`），避免"打爆一个坏模型拖垮整条链路"。**Trade-off**：加权随机用的是 `random.random() ^ (1/weight)`（Python 指数运算），数学上等价于"按权重概率采样"，但**不是严格轮询**——少量请求下可能分布不均；要严格均摊需要把"上一次选中的 index"也作为种子，但这会增加状态。当前实现的 trade-off 是"实现极简 + 概率正确"，适合多模型量级 < 20 的场景。

---

## 5. 数据流图（RAG 全链路）

### 5.1 RAG 数据流

```mermaid
flowchart LR
    subgraph WRITE["写入路径 (ETL)"]
        UPLOAD["用户上传 PDF/TXT<br/>POST /documents/upload"]
        SAVE["落盘到 uploads/<br/>doc_id_filename"]
        PARSE["DocumentParser<br/>按 MIME 选 pypdf / text"]
        CHUNK["DocumentChunker<br/>recursive / fixed / paragraph<br/>默认 512 token + 64 overlap"]
        CHUNKS_TBL["document_chunks<br/>(PostgreSQL)"]
        VEC_TBL["⚠️ Milvus 向量<br/>未回写<br/>(vector_id=None)"]
    end

    subgraph READ["读取路径 (检索)"]
        QUERY["用户问题 q"]
        EMBED["embed_query<br/>(sentence-transformers)"]
        VEC_SEARCH["Milvus ANN 检索<br/>(IVF_FLAT, nprobe=16)"]
        BM25["BM25 内存索引<br/>(Okapi k1=1.5 b=0.75)"]
        RRF["RRF 倒数排名融合<br/>(k=60)"]
        RERANK["Reranker<br/>(cross-encoder 可选)"]
        CONTEXT["top-k 上下文"]
        PROMPT["Prompt 组装<br/>system + context + history + user"]
        LLM["LLM 生成<br/>(经 ModelRouter)"]
        ANSWER["answer + citations"]
    end

    UPLOAD --> SAVE --> PARSE --> CHUNK --> CHUNKS_TBL
    CHUNKS_TBL -. "❌ 缺管道" .-> VEC_TBL

    QUERY --> EMBED
    EMBED --> VEC_SEARCH
    QUERY --> BM25
    VEC_SEARCH --> RRF
    BM25 --> RRF
    RRF --> RERANK
    RERANK --> CONTEXT
    CONTEXT --> PROMPT
    PROMPT --> LLM
    LLM --> ANSWER

    %% 缓存
    SEM["Redis 语义缓存<br/>(embed + cosine >= 0.95)"]
    LLM -. "结果回写" .-> SEM
    QUERY -. "下次同义查询" .-> SEM
    SEM -. "命中" .-> ANSWER

    style VEC_TBL fill:#FFB6C1,stroke:#FF0000,stroke-dasharray: 5 5
    style SEM fill:#E0FFFF
```

### 5.2 图说

RAG 链路是"**两段式**"：**写入路径**（橙色，文档上传 → 解析 → 分块 → PG 落库）和**读取路径**（蓝色，问题 → 嵌入 → 向量 + BM25 → RRF 融合 → 重排 → 组装 prompt → LLM）。**多路召回 + RRF 融合**是核心设计：向量检索擅长语义相似、BM25 擅长精确关键词（如型号、专有名词），RRF 用 `1/(k+rank)` 公式按排名倒数加权融合（`retriever.py:262-285`），不需要分值归一化。**Redis 语义缓存**是性能加速器：用同样的嵌入模型把 query 编码后和历史条目做余弦相似度匹配，≥0.95 直接命中（`redis_cache.py:125-186`）。**Trade-off / 当前断头**：写入路径上 `document.py:64-72` 把 `vector_id=None` 写进 PG，意味着 Milvus **没有真实向量入库**——任何向量检索都查不到东西，**RAG 实际跑不通**。这是 `v1_health_check.md` 标记的 P0 项之一，修复方式是在 `ETLPipeline.run_bytes` 的 `on_chunks` 回调里调 `MilvusManager.insert()`，并在 chunk 上回填 `vector_id`。另外 BM25 索引是**进程内**的，多副本部署需要换成 Elasticsearch/Redisearch；语义缓存用的是**行扫 + 嵌入比较**，超过 200 条后召回质量会下降，要换成真正的向量索引（Milvus/Redis-VSS）。

---

## 6. 部署架构（Deployment Topology）

### 6.1 docker-compose 编排

```mermaid
graph TB
    subgraph HOST["宿主机 (docker-compose)"]
        subgraph APP_NET["bridge 网络 (默认)"]
            APP["app<br/>uvicorn :8000<br/>enterprise-ai-agent-app"]
        end

        subgraph DATA_LAYER["数据/中间件层"]
            PG["postgres:16-alpine<br/>:5432<br/>agent_db<br/>(健康检查: pg_isready)"]
            REDIS["redis:7-alpine<br/>:6379 (appendonly)<br/>KV + 语义缓存"]
        end

        subgraph MILVUS_STACK["Milvus 独立集群 (v2.4.15)"]
            MILVUS["milvus<br/>standalone :19530<br/>(gRPC) + :9091 (metrics)"]
            ETCD["etcd:v3.5.5<br/>:2379<br/>元数据"]
            MINIO["minio:latest<br/>:9000 (S3) + :9001 (console)<br/>对象存储 (binary log / index)"]
        end

        subgraph VOLUMES["持久化卷"]
            V_PG[(postgres_data)]
            V_REDIS[(redis_data)]
            V_ETCD[(etcd_data)]
            V_MINIO[(minio_data)]
            V_MILVUS[(milvus_data)]
        end
    end

    BROWSER["用户浏览器<br/>(Streamlit 8501)"] -- "HTTP" --> APP

    APP -- "asyncpg / psycopg2" --> PG
    APP -- "redis.asyncio" --> REDIS
    APP -- "pymilvus gRPC" --> MILVUS

    PG --- V_PG
    REDIS --- V_REDIS
    MILVUS -- "ETCD_ENDPOINTS" --> ETCD
    MILVUS -- "MINIO_ADDRESS" --> MINIO
    ETCD --- V_ETCD
    MINIO --- V_MINIO
    MILVUS --- V_MILVUS

    %% 健康/启动顺序
    APP -. "depends_on:<br/>postgres:healthy" .-> PG
    APP -. "depends_on:<br/>redis:started" .-> REDIS
    APP -. "depends_on:<br/>milvus:started" .-> MILVUS
    MILVUS -. "depends_on:<br/>etcd:started" .-> ETCD
    MILVUS -. "depends_on:<br/>minio:started" .-> MINIO

    %% Streamlit
    STREAMLIT["web.py (host 进程)<br/>Streamlit :8501<br/>(未纳入 compose,<br/>需 uv run 启动)"] -- "HTTP :8000" --> APP

    style MILVUS_STACK fill:#FFF8DC
    style DATA_LAYER fill:#E6F3FF
    style APP fill:#E0FFE0
    style STREAMLIT fill:#FFE4E1,stroke-dasharray: 5 5
```

### 6.2 图说

部署拓扑按 **"应用 → 数据/中间件 → 第三方依赖"** 三段组织。**`app` 容器**是单进程的 FastAPI，通过 host network 暴露 `:8000`，环境变量从 `.env` 注入（`OPENAI_API_KEY` 等）。**PostgreSQL + Redis** 是项目自管的"标准件"，Postgres 用 `pg_isready` 做 healthcheck，让 app 的 `depends_on: service_healthy` 真正生效（避免启动时 race condition）。**Milvus 不是单容器**——它依赖 etcd（元数据）+ MinIO（对象存储）才能跑起来，这是 Milvus standalone 模式的硬性要求（见 `docker-compose.yml:54-101`），首次启动要 30-60 秒就绪。**Trade-off**：(1) 全部用 named volume 持久化，宿主机故障可恢复，但**没有备份策略**（应该加 `pg_dump` cron + MinIO lifecycle）；(2) `app` 只有 1 个副本，**没有水平扩展**——多副本下 `ModelRouter`/`IntentRecognizer` 单例会变多份（OK，因为 stateless），但 `Tracer` 是**进程内**的，多副本下 trace 散在各处，需要改成中心化存储（OTLP/Jaeger 或写 `trace_logs` 表）；(3) Streamlit **没有纳入 compose**（`web.py` 注释里写"未纳入 compose"），意味着生产部署要单独跑 `uv run streamlit run web.py`，这是 P1 的可改进点。

---

## 7. 设计原则 & Trade-off 总结

| 维度 | 选择 | Trade-off |
| --- | --- | --- |
| **分层** | API / Core / Infra 三层 + ETL 旁路 | 单测和替换容易，跨层调用绕一圈；当前 chat 路径绕过 Orchestrator 走捷径 |
| **依赖管理** | 业务层用 `Protocol` 依赖倒置 | 单测可 mock，但增加初学者理解成本；当前 `chat.py` 直接 new `ModelRouter` 没走协议 |
| **LLM 调用** | 多模型 + 优先级 + 加权 + 熔断 + 重试 | 4 层防护（路由选 → 熔断快失败 → tenacity 重试 → 降级），代价是失败时延放大（worst case 3 模型 × 3 次重试） |
| **状态管理** | 全内存单例 (`_router_singleton`, `_tracer`, `_intent`) | 实现简单，零分布式问题；多副本下 `Tracer` 数据不共享 |
| **持久化** | PG (关系数据) + Milvus (向量) + MinIO (Milvus 内部) + Redis (缓存) | 各司其职，但运维栈重；单机演示可行，K8s 化要拆 Helm chart |
| **可观测性** | loguru 日志 + 内存 Tracer Span | 接入轻量；缺 metrics（Prometheus）、缺 trace 持久化、缺 OTLP 导出 |
| **健壮性** | 熔断 / 重试 / 降级 / `max_tokens` 上限 / 显存 Pydantic 校验 | 防御性编程到位；唯独 RAG 写入路径未回填 `vector_id`，是"已知断头" |
| **可扩展性** | 业务层 Protocol + 基础设施可替换 | 加新模型：往 `ModelConfig` 列表加一条；加新工具：实现 `Tool` 协议注册到 `ToolRegistry`；加新检索源：在 `MultiRetriever` 加一路 |
| **前端集成** | Streamlit 演示页（无认证 / 无状态后端） | 30 秒启动，是简历作品加分项；不适合直接上线，需要套 React + Auth |

---

## 8. 与简历 & 其他文档的对齐

| 简历 / 文档说法 | 本架构图对应章节 | 现状 |
| --- | --- | --- |
| "动态 AI 模型路由方案"<br/>(详见 `ai_model_routing_design.md`) | §4 多模型路由决策流程 | ✅ 与代码 `model_router.py:78-137` 完全对齐 |
| "前端 + AI Agent 全栈作品" | §1 系统总览（Streamlit 客户端 + FastAPI 后端） | ✅ |
| "软考系统架构设计师"<br/>（架构理解 + 文档能力） | §1~§6 完整视图 + §7 原则表 | ✅ |
| "智能 RAG 知识库" | §5 RAG 数据流 | ⚠️ 检索 + 重排 + 生成已实现；**写入路径未回写 Milvus**（v1_health_check 标记 P0） |
| "可观测性 / 链路追踪" | §3 时序图 + §7 可观测性 | ⚠️ Span 树在内存；持久化到 PG 的 `trace_logs` 表模型已建好（`models.py:132-150`），但**实际未写入** |

---

## 9. 后续可改进（衔接 v1_health_check）

1. **把 `Orchestrator` 接入 `chat.py`**：把 `model_preference` 解析为 `IntentContext.preferred_mode`，Plan-Execute 失败时降级 ReAct。
2. **补 RAG 写入路径**：`ETLPipeline.run_bytes` 加 `on_chunks` 回调调 `MilvusManager.insert()`，并在 PG 回填 `vector_id`。
3. **把 `trace_logs` 落库**：在 `chat.py` 的 `end_span` 处写一行 `TraceLog`，把内存 trace 持久化。
4. **加性能 benchmark**：用 `wrk`/`locust` 跑 `/chat` + `/chat/stream`，对比单模型 vs 多模型路由在 P99 上的差异。
5. **Streamlit 入 compose**：加一个 `web` service，让 `docker compose up` 一键起全栈。

---

> 维护说明：本文件与代码同步；如改了 `model_router.py` / `circuit_breaker.py` / `docker-compose.yml`，请同步更新 §4、§6。
