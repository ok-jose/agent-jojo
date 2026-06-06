# agent-jojo

> FastAPI · Streamlit · 多模型智能路由 · 文档 RAG · ReAct / Plan-and-Execute 编排
> OpenAI 兼容协议，可接 OpenAI / 通义 / DeepSeek / LongCat / 自建网关等任意兼容服务

---

## 1. 这是什么

企业级 AI Agent 平台骨架。后端 FastAPI 跑多模型路由、文档 RAG、ReAct/Plan-and-Execute 编排，前端用 Streamlit 做轻量演示页。

**核心特性**：

- **多模型智能路由**：优先级调度 + 同优先级加权随机 + 三态熔断 + 失败自动降级 + tenacity 指数退避重试
- **完整的 Agent 编排骨架**：ReAct 逐步推理、Plan-and-Execute 规划执行、Reflection 质量反思、Orchestrator 通过 Protocol 解耦
- **文档 RAG 管道**：PDF/Word/TXT 解析 → 智能分块 → 向量 + BM25 → RRF 混合检索 → 重排序 → 引用生成

---

## 2. 全栈架构

```mermaid
graph TB
    Client[Streamlit / API Client]

    subgraph Edge["接入层 app/api/routes"]
        Chat["/chat, /chat/stream"]
        Doc["/documents/upload, /documents/"]
        Health["/health, /health/ready"]
    end

    subgraph Core["领域核心 app/core"]
        Intent["IntentRecognizer<br/>树形 + 置信度"]
        Orch["AgentOrchestrator<br/>Protocol 依赖倒置"]
        ReAct[ReActAgent]
        Planner[PlannerAgent]
        Reflect[ReflectionAgent]
        RAG["RAG 管道<br/>向量+BM25+RRF"]
        Memory["MemoryManager<br/>短期 + 长期"]
        Tools["ToolRegistry<br/>calculator/database/search"]
    end

    subgraph Infra["基础设施 app/infrastructure"]
        Router["ModelRouter<br/>优先级 + 加权 + 熔断 + 降级"]
        Breaker["CircuitBreaker<br/>Closed/Open/Half-Open"]
        VecDB[("Milvus<br/>向量库")]
        Cache[("Redis<br/>短期记忆 + 缓存")]
        PG[("PostgreSQL<br/>文档元数据 + chunks")]
        Trace["Tracer<br/>span + event"]
    end

    subgraph ETL["数据管道 app/etl"]
        Parse["parser<br/>unstructured + pypdf"]
        Chunk["chunker<br/>语义分块"]
        Pipe["pipeline<br/>ETLPipeline"]
    end

    LLM[(OpenAI 兼容 API)]

    Client --> Edge
    Chat --> Intent
    Chat --> Router
    Doc --> Pipe
    Pipe --> Parse
    Pipe --> Chunk
    Chunk --> PG
    Chunk -.向量回填待补.-> VecDB
    Router --> Breaker
    Router --> LLM
    Orch --> Router
    Orch --> ReAct
    Orch --> Planner
    Orch --> Reflect
    Orch --> Memory
    Orch --> Tools
    Orch --> Trace
    RAG --> VecDB
    RAG --> PG
    RAG --> Router
```

---

## 3. 设计原则

| # | 原则 | 体现 |
| --- | --- | --- |
| ① | **分层隔离** | API / 核心 / 基础设施 / 数据管道 4 层；上层不知道下层实现细节 |
| ② | **依赖倒置** | Orchestrator 通过 Protocol 解耦，单测用 InMemory 实现即可跑通 |
| ③ | **韧性优先** | 熔断（5 失败/60s）+ 重试（tenacity 指数退避）+ 降级（候选顺序回退）|
| ④ | **可观测先行** | 每个请求生成 trace_id，span + event 流全程留痕；健康检查分 live / ready 两级 |
| ⑤ | **协议兼容** | OpenAI 兼容 API 统一抽象；任何兼容服务零代码切换 |

---

## 4. 技术栈

| 类别 | 技术 | 版本 |
| --- | --- | --- |
| Web UI | Streamlit | ≥1.40 |
| 后端框架 | FastAPI + Uvicorn | ≥0.115 / ≥0.34 |
| Agent / LLM | LangChain + LangGraph + OpenAI SDK | ≥0.3 / ≥0.3 / ≥1.60 |
| 向量库 | Milvus (pymilvus) | ≥2.5 |
| 缓存 | Redis | ≥5.2 |
| 关系库 | PostgreSQL + SQLAlchemy (async) | ≥2.0 |
| 校验 | Pydantic v2 + pydantic-settings | ≥2.10 / ≥2.7 |
| 文档处理 | unstructured + pypdf + sentence-transformers | ≥0.16 / ≥5.0 / ≥3.3 |
| 韧性 | tenacity + httpx + loguru | ≥9.0 / ≥0.28 / ≥0.7 |
| 依赖管理 | uv（Rust 实现） | — |
| 代码质量 | ruff + mypy + pytest | ≥0.8 / ≥1.13 / ≥8.0 |
| Python | — | ≥3.11 |

---

## 5. 快速开始

### 前置条件

- [uv](https://docs.astral.sh/uv/) — 一站式 Python 包管理
- Docker + Docker Compose — 跑 Postgres / Redis / Milvus 中间件
- Python 3.11+（uv 自动管理）

### 本地开发

```bash
# 1. 安装依赖
uv sync

# 2. 配置环境变量
cp .env.example .env
$EDITOR .env  # 至少填 OPENAI_API_KEY

# 3. 启动中间件
docker compose up -d postgres redis etcd minio milvus

# 4. 启动 API（热重载）
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 5. （可选）启动 Web UI
uv run streamlit run web.py --server.port 8501
```

访问：
- API 根：<http://127.0.0.1:8000/api/v1/health>
- Swagger 文档：<http://127.0.0.1:8000/docs>
- Web UI：<http://127.0.0.1:8501>

### Docker Compose 一键起

```bash
docker compose up -d --build
```

包含服务：`app(8000)` / `postgres(5432)` / `redis(6379)` / `milvus(19530)` / `etcd` / `minio(9000)`。

### 注意事项

1. 首次启动 Milvus 需要 30-60s 就绪
2. `.env` 里的 `OPENAI_API_KEY` 是占位符，必须填真实 key
3. Milvus 需 1GB+ 内存；纯跑对话可不启 Milvus（chat 不依赖向量库）

### 验证

```bash
curl http://127.0.0.1:8000/api/v1/health  # 健康检查
curl -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"你好"}],"temperature":0.7}'
```

---

## 6. 项目结构

```
agent-jojo/
├── app/
│   ├── main.py · config.py             # FastAPI 入口 + 配置
│   ├── api/routes/                     # chat / document / health
│   ├── core/
│   │   ├── agent/                      # Orchestrator + ReAct + Planner + Reflection
│   │   ├── intent/                     # 树形分类 + 置信度 + 澄清引导
│   │   ├── rag/                        # 向量 + BM25 + RRF + 重排 + 生成
│   │   ├── memory/                     # 短期（Redis）+ 长期（向量）
│   │   └── tools/                      # registry + calculator/database/search
│   ├── infrastructure/
│   │   ├── llm/                        # ModelRouter + CircuitBreaker
│   │   ├── vectordb/ · cache/ · database/  # Milvus · Redis · PostgreSQL async
│   │   └── trace/                      # Tracer（span + event）
│   ├── etl/                            # parser + chunker + pipeline
│   └── models/                         # Pydantic schemas + enums
├── web.py                              # Streamlit 前端
├── pyproject.toml · docker-compose.yml · .env.example
├── tests/                              # pytest 单测（72 用例）
├── scripts/                            # benchmark 等工具脚本
└── docs/                               # 架构 / 路由策略 / 踩坑等文档
```

---

## 7. API 接口

所有接口前缀 `/api/v1`：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 存活探针（轻量，不依赖 DB） |
| GET | `/health/ready` | 就绪探针（探测 DB 连通性） |
| POST | `/chat` | 非流式对话（含意图识别 + 链路追踪） |
| POST | `/chat/stream` | 流式对话（SSE 协议，含 trace_id） |
| POST | `/documents/upload` | 上传文档 → ETL 分块 → 写 PG |
| GET | `/documents` | 列出已入库文档元数据 |

完整 OpenAPI 文档：启动后访问 `/docs`。

---

## 8. 设计文档

| 文档 | 内容 |
| --- | --- |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 系统架构 + 6 张 Mermaid 图（系统总览 / 模块依赖 / 请求时序 / 路由决策 / RAG 数据流 / 部署拓扑） |
| [docs/ai_model_routing_design.md](docs/ai_model_routing_design.md) | 多模型路由策略设计 + 熔断阈值 trade-off 决策记录 |
| [docs/LESSONS_LEARNED.md](docs/LESSONS_LEARNED.md) | 6 个 LLM 集成踩坑（LongCat 额度 / 套餐 key / Coding Plan 协议 / shell env 优先级 / key 格式 / 跨平台 key 路由） |
| [docs/BENCHMARK.md](docs/BENCHMARK.md) | 性能基准报告（P50/P95/P99 + token 成本对比） |
| [docs/v1_health_check.md](docs/v1_health_check.md) | 项目体检报告 |
| [docs/orchestrator-guide.md](docs/orchestrator-guide.md) | Orchestrator 三种 Agent 模式 + Protocol 依赖倒置说明 |

---

## 9. 路线图

- **v1.1** — 性能 benchmark 扩展多模型对比、Orchestrator 接入 chat 路由、RAG chat 路径补全
- **v2.0** — 端到端评测集、WebSocket 双工流、文档权限隔离、OTLP trace 导出

**不会做**：K8s 部署 · 微服务拆分 · 多语言 SDK · 100% 测试覆盖率 · 重写 UI

---

## 10. License

MIT
