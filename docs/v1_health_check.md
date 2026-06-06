# agent-jojo 项目体检报告 v1

> 体检时间：2026-06-05
> 体检范围：代码 + 文档 + 简历对齐度
> 目的：作为后续 1 个月内打磨工作的依据（不出代码、不做 UI 美化）

---

## 0. 一句话结论

**agent-jojo 已经是一个"会跑、能演示"的企业级 AI Agent 骨架**（FastAPI + Streamlit + Milvus/Postgres/Redis + 多模型路由 + 熔断 + ReAct/Plan-Execute 编排），但相对于简历"前端 + AI Agent 全栈作品"定位，**最缺的不是功能，而是"被看见"的三件事**：

1. **踩坑沉淀**（6 个 LLM 集成坑没有写出来）
2. **测试 + CI**（4660 行 Python 零测试，没有 GitHub Actions）
3. **路由策略文档**（简历里点名的 `ai_model_routing_design.md` 不存在）

**这 3 件事的优先级 > 任何新功能。**

---

## 1. 项目结构摘要（已读代码确认）

### 1.1 代码体量

| 类别 | 行数 | 说明 |
| --- | --- | --- |
| `app/` 总计 | **4659 行** | 23 个 Python 文件 |
| `app/core/agent/` | 1172 行 | 编排器（397）+ Planner（329）+ ReAct（290）+ Reflection（156） |
| `app/core/rag/` | 526 行 | 检索（307）+ 生成（135）+ 重排（84） |
| `app/core/memory/` | 395 行 | 短期（172）+ 长期（173）+ 管理者（50） |
| `app/core/tools/` | 240 行 + 3 个内置工具 | registry + router + calculator/database/search |
| `app/api/routes/` | 314 行 | chat（164）+ document（108）+ health（42） |
| `app/infrastructure/llm/` | 346 行 | model_router（207）+ circuit_breaker（127） |
| `app/infrastructure/{db,cache,vectordb,trace}/` | 共 ~620 行 | SQLAlchemy 异步、Redis、Milvus、Tracer |
| `app/etl/` | 274 行 | parser + chunker + pipeline |
| `web.py` | 144 行 | Streamlit 前端 |

### 1.2 已经写完的能力

| 模块 | 状态 | 关键文件 |
| --- | --- | --- |
| 多模型智能路由 | ✅ 完整 | `app/infrastructure/llm/model_router.py`（优先级 + 加权随机 + 熔断 + 降级） |
| 三态熔断器 | ✅ 完整 | `app/infrastructure/llm/circuit_breaker.py`（Closed/Open/Half-Open + 试探） |
| 重试（tenacity 指数退避） | ✅ 完整 | model_router 内 1s/2s/4s 最多 3 次 |
| ReAct Agent | ✅ 完整 | `app/core/agent/react_agent.py`（290 行 Thought/Action/Observation 模板） |
| Plan-and-Execute | ✅ 完整 | `app/core/agent/planner.py`（329 行，支持重规划） |
| Reflection（质量评分） | ✅ 完整 | `app/core/agent/reflection.py`（156 行） |
| Agent 编排器 | ✅ 完整 | `app/core/agent/orchestrator.py`（397 行，含 5 个 Protocol 依赖倒置） |
| 树形意图识别 | ✅ 完整 | `app/core/intent/recognizer.py`（112 行，置信度 + 澄清引导） |
| 多路混合检索 | ✅ 完整 | `app/core/rag/retriever.py`（307 行，向量 + BM25 + RRF） |
| 重排序 + 引用生成 | ✅ 完整 | `app/core/rag/reranker.py` + `generator.py` |
| 短期/长期记忆 | ✅ 完整 | `app/core/memory/`（Redis 窗口 + 向量召回） |
| 工具注册 + 路由 + 3 个内置工具 | ✅ 完整 | calculator / database / search |
| 文档 ETL | ✅ 完整 | `app/etl/`（parser + chunker + pipeline） |
| FastAPI 接入层 | ✅ 完整 | chat (SSE+非流) / document / health (live+ready) |
| Streamlit 前端 | ✅ 完整 | `web.py`（侧边栏文档管理 + 流式对话 + 健康检查） |
| 链路追踪 | ✅ 完整 | `app/infrastructure/trace/tracer.py`（内存 span + event log） |
| Docker Compose | ✅ 完整 | app + postgres + redis + milvus + etcd + minio |

### 1.3 关键"断头"问题

| 问题 | 证据 | 位置 |
| --- | --- | --- |
| **RAG 完全没接入 chat API** | chat.py 直接调 `ModelRouter.chat()`，没有调用 RAG 的 generator / retriever | `app/api/routes/chat.py:85` |
| **Orchestrator 完全没接入 chat API** | `Orchestrator` 已实现完整，但 chat.py 没 import 它 | `app/api/routes/chat.py:1-20`（imports）vs `app/core/agent/orchestrator.py:1-20` |
| **文档上传后没写 Milvus** | `document.py` 只把 chunk 写进 Postgres，`vector_id=None` | `app/api/routes/document.py:64-72` |
| **git main 分支 0 commit** | `git log` 报"no commits" | `.git/` 存在但空 |
| **零测试** | 没有 `tests/` 目录，pyproject 只声明了 pytest 依赖 | `pyproject.toml:43-48` |
| **无 CI** | 没有 `.github/workflows/` | 不存在 |
| **缺简历点名的 `ai_model_routing_design.md`** | 简历第 130 行说"详见 `ai_model_routing_design.md`"，但项目里没有 | 不存在 |
| **缺 `LESSONS_LEARNED.md`** | 用户有 6 个 LLM 集成踩坑（长猫额度、minimax key 类型、Coding Plan 协议、shell env 优先级、OpenAI 官方 key、跨平台 key 路由），但没沉淀 | 不存在 |
| **没有性能 benchmark** | 任何 RPS / P99 / token 成本数据 | 不存在 |

> **OPTIMIZATION_TODO.md 已经识别了其中 3 项**（测试、RAG 接入、向量写回），但用户还没动手做——是本报告的重点打磨方向。

---

## 2. 简历定位对照

### 2.1 简历的"用户自我定位"

从 `jose_ai_pd_v2.md` 提取：

| 项 | 简历原文 | agent-jojo 当前匹配度 |
| --- | --- | --- |
| 真实身份 | 李刚 / 32 / 杭州 / 9 年前端 + 软考高级架构师 | ✅ 与项目作者一致 |
| 自我定位 | "前端转 AI 的新手，python 也不熟练" | — |
| agent-jojo 故事线 | "9 年前端 + 软考架构师 + 1 个月 AI Agent 实战" = 前端 + AI Agent 全栈人才 | — |
| 简历里 agent-jojo 的间接证据 | 简历第 130 行：设计并落地**动态 AI 模型路由方案**，根据任务类型自动匹配最优模型，兼顾质量、成本与可用性（详见 `ai_model_routing_design.md`） | ⚠️ **路由方案在代码里完整实现了（model_router.py + circuit_breaker.py），但 `ai_model_routing_design.md` 不存在**——这是硬伤 |
| 招聘方向 | 国内大厂 AI Agent 产品经理 / 平台技术负责人 / AI Agent 全栈工程师 | — |
| 时间窗 | 1 个月内出简历作品 v1.0 | — |

### 2.2 简历"作品应有的卖点" vs 实际有 / 没有

| 卖点（针对大厂 + 前端转 AI 实战学习者） | 当前项目状态 | 优先级 |
| --- | --- | --- |
| README 30 秒讲清"前端 + AI Agent 全栈"定位 | ❌ README 第 1 行写的是"企业级 AI Agent 基础骨架"，没有"前端人做的 AI Agent 全栈"故事 | **P0** |
| 架构图（呼应软考高级架构师） | ⚠️ 有 mermaid 但只是目录结构图，**缺一张"全栈架构 + 数据流 + 部署视图"** | **P0** |
| 完整 Demo + 一键启动 | ✅ docker compose + uv run 步骤齐 | 已有 |
| 踩坑记录 LESSONS_LEARNED.md | ❌ 没有 | **P0** |
| 关键单测（路由 / 降级 / 限流 / 熔断） | ❌ 零测试 | **P0** |
| 模型路由策略文档 + trade-off 决策记录 | ❌ **简历点名了 `ai_model_routing_design.md`**，不存在 | **P0** |
| 基础性能 benchmark（RPS / P99 / token 成本） | ❌ 没有 | P1 |
| CI（GitHub Actions：lint + test + mypy） | ❌ 没有 | P1 |
| Streamlit 轻量演示页 | ✅ 有 | 已有 |
| 基础 UI 截图 | ❌ 没有 | P1 |

### 2.3 简历里"产品经验"如何反向校验项目质量

| 简历里产品侧的能力 | 项目里应该有但目前没有的对应物 |
| --- | --- |
| "主导 AI Agent 编排平台" | 实际项目里编排器已实现但**没接入 chat**，等于"产品方案 + 工程实现脱节"——需要补上 |
| "AI Ops 监控模块，定义 AI Agent 执行链路状态指标" | Tracer 只能在内存里查，**没有 metrics endpoint / OTLP 导出**——可以补一个 `/metrics` |
| "动态 AI 模型路由方案" | 代码完整，**缺一份设计文档解释 trade-off**（为什么 priority + weighted random？熔断阈值怎么选？） |
| "Trantor 2.0 抽象 40+ 节点类型" | tools 抽象合理，但**只有 3 个内置工具**，简历的对比需要解释："为了从零搭骨架，先实现 3 个 demo 工具，扩展性靠 Protocol + registry 保障" |
| "低代码平台 21+ 组件" | Streamlit 前端只有基础对话 + 文档管理，**没有"可视化编排"的影子**——但用户定位是"实战学习 + 作品"，不是真要复制 Trantor |

---

## 3. 四维度差距清单

### 维度 A：文档（README / 架构图 / 踩坑 / 路由策略）

| # | 差距点 | 现状 | 应该做到 | 优先级 |
| --- | --- | --- | --- | --- |
| A1 | README 缺"30 秒定位"导言 | 第 1 行写"企业级 AI Agent 基础骨架"，HR/面试官 5 秒内看不出"前端转 AI 全栈"故事 | 重写 README 第 1 节："我是谁 / 项目是什么 / 我解决了什么 / 怎么跑起来"，3 段内讲清楚 | **P0** |
| A2 | 缺 `docs/ai_model_routing_design.md` | **简历第 130 行点名了**，项目里不存在 | 写一份 800-1500 字的设计文档：为什么多模型？优先级 + 加权怎么定？熔断阈值（5 次/60s）怎么选？降级顺序？附 trade-off 表 | **P0** |
| A3 | 缺 `docs/LESSONS_LEARNED.md` | 6 个 LLM 集成踩坑（longcat 额度、minimax key 类型、Coding Plan 协议、shell env 优先级、OpenAI 官方 key 格式、跨平台 key 路由）没沉淀 | 写 6 节，每节结构：症状 / 根因 / 解决 / 教训 | **P0** |
| A4 | 缺"全栈架构图" | 现有 mermaid 是 4 层目录结构图 | 画 3 张图：① 部署/数据流（Client → API → 编排器 → 多模型 + 向量库 + 关系库）② 时序图（chat 完整调用链）③ 状态机（熔断器三态转换） | **P0** |
| A5 | 缺架构决策记录 (ADR) | 没有任何 "我们为什么这么设计" 的痕迹 | 在 docs/ 下加 docs/adr/0001-0005.md 记录 5 个关键决策（如"为什么用 Protocol 而不是 ABC 抽象编排器依赖"） | P1 |
| A6 | API 文档不完整 | OpenAPI tags / descriptions 缺失（OPTIMIZATION_TODO #9） | 给每个端点加 summary / description / response example | P1 |
| A7 | 缺 CHANGELOG | 没有版本变更记录 | 0.1.0 起步，按 Keep a Changelog 规范 | P2 |

### 维度 B：代码质量（测试 / CI / 工程化）

| # | 差距点 | 现状 | 应该做到 | 优先级 |
| --- | --- | --- | --- | --- |
| B1 | **零测试** | 4660 行 Python 没有 `tests/` | 至少 4 个核心单测：① ModelRouter 多模型降级（mock 2 个 provider，一个 500 一个 ok）② CircuitBreaker 三态转换 ③ IntentRecognizer 置信度边界 ④ 编排器 ReAct 路径 + 降级路径（用 InMemoryTracer 验证事件流） | **P0** |
| B2 | **无 CI** | 没有 `.github/workflows/` | 加 `ci.yml`：lint（ruff） + format check + mypy + pytest，跑在 Python 3.11 / 3.12 matrix | **P0** |
| B3 | **RAG 死代码** | retriever / reranker / generator 完整实现但 chat 路由没调用 | chat 路由加 RAG 触发条件：意图识别为"文档/总结"时走 RAG 检索，把 evidence 塞进 LLM 上下文，response 加 citations | **P0** |
| B4 | **Orchestrator 死代码** | 已实现 397 行 + Protocol 抽象 + 反思/降级，但 chat 路由没用 | 同上：chat 路由接编排器，session_id 用 request.headers 或生成 | **P0** |
| B5 | 文档上传后没写向量库 | document.py 写 PG 但 Milvus 落空 | 走 `ETLPipeline.run_bytes` 的 `on_chunks` 回调 → 嵌入 → 写 Milvus → 回填 `vector_id` | **P0** |
| B6 | ModelRouter 单例化（OPTIMIZATION_TODO #6） | `_router_singleton` 懒加载但只支持单 model | 改在 lifespan 里建好，支持多 ModelConfig 注入（priority/weight 真正跑起来） | P1 |
| B7 | `datetime.utcnow` 弃用 | 部分文件用旧 API | 改 `datetime.now(timezone.utc)` | P2 |
| B8 | 无 git commit | main 分支 0 commit | 第一次提交按 Conventional Commits 规范打 baseline | P1 |
| B9 | 缺 LICENSE / SECURITY / CONTRIBUTING 模板 | 只有 pyproject 里写 MIT | 补 LICENSE / SECURITY.md / 简化版 CONTRIBUTING | P2 |

### 维度 C：工程化（性能 / 可观测 / 限流降级）

| # | 差距点 | 现状 | 应该做到 | 优先级 |
| --- | --- | --- | --- | --- |
| C1 | **没有性能 benchmark** | 完全没有数据 | 用 `wrk` / `locust` / 自写 Python 压测脚本，输出：① /chat 单流 P50/P95/P99 ② /chat/stream 首 token 延迟 ③ /documents/upload 大文件（10MB PDF）吞吐 ④ 多模型切换耗时的 token 成本对比（mini vs 4o） | P1 |
| C2 | **没有 rate limit** | OPTIMIZATION_TODO #5 提到 | 简易实现：`slowapi`（FastAPI 限流中间件），按 IP + path 限流，文档加 rate-limit-response-headers | P1 |
| C3 | **没有 auth** | OPTIMIZATION_TODO #4 提到 | 至少 API Key 鉴权中间件（X-API-Key header → 校验 → 注入 request.state.user），保护 /chat 和 /documents | P1 |
| C4 | 可观测性只到内存 | Tracer 只 append 到 list | 至少把 span event 序列化成 JSON 写日志（loguru 已有）；可加 `/api/v1/traces/{trace_id}` 查询 | P1 |
| C5 | 熔断器可观测 | 没有 metrics endpoint | 简单加 `/api/v1/llm/breakers` 返回各 model 状态（closed/half_open/open） + 失败计数 | P1 |
| C6 | `app/etl/pipeline.py` 失败重试缺 | ETL 失败直接抛 422 | 加 tenacity 装饰器：parser / chunker 临时故障重试 3 次 | P2 |
| C7 | SSE 缺少客户端断连检测 | `_stream_generator` 没感知 client disconnect | 用 `request.is_disconnected()` 提前 break，释放上游 | P2 |

### 维度 D：差异化（前端 / 软考架构师）

| # | 差距点 | 现状 | 应该做到 | 优先级 |
| --- | --- | --- | --- | --- |
| D1 | **缺一张"全栈架构总览图"作为简历敲门砖** | 现有 mermaid 只是目录结构 | 在 README 顶部加一张"端到端架构图"：Streamlit/Client → FastAPI → 编排器（ReAct/Planner/Reflect）→ 多模型路由（优先级/加权/熔断/降级）→ OpenAI 兼容 API；旁路：ETL → Milvus + PG + Redis；右下角小窗：链路追踪 + 健康检查 | **P0** |
| D2 | **软考架构师资质的"落地证据"散落** | orchestrator-guide.md 提了 Protocol 依赖倒置 / 分层，但 README 没提领 | 在 README "设计原则" 节里写 5 条：① 分层（API/核心/基础设施/数据管道）② 依赖倒置（5 个 Protocol）③ 韧性优先（熔断 + 限流 + 重试）④ 可观测先行（Tracer + Health Probe）⑤ 协议兼容（OpenAI 兼容 API） | **P0** |
| D3 | **前端差异化体现不足** | Streamlit 145 行，只做了对话 + 文档管理 | 在不增加复杂度的前提下加 1-2 个"前端能力 demo"页：① "模型路由实时面板"：用 `st.metric` + `st.line_chart` 展示每个模型的请求数 / 失败率 / 平均延迟 ② "trace 可视化"：用 mermaid 渲染最近一次完整 trace 的 span tree | P1 |
| D4 | 没有"前后端分工"说明 | README 只列目录 | 加一节"前后端职责"，呼应简历"前端 + AI Agent 全栈"——前端：Streamlit 演示页 / API 客户端封装；后端：FastAPI 接入 / 编排 / 基础设施 | P1 |
| D5 | 没有"1 个月从零搭建"的故事化叙述 | — | 在 README 末尾加 "Project Story" 短文：为什么做 / 怎么学 / 踩了什么坑 / 下一步 | P1 |
| D6 | 缺项目截图 / GIF | — | Streamlit 跑起来截 3 张：对话页、文档管理、模型路由面板 | P1 |
| D7 | 没有 demo 数据 | 上传 PDF 才能测 RAG | 在 `examples/` 放 1-2 个 demo 文档（公开数据集或脱敏的"产品白皮书"），README 一句命令就能跑通端到端 | P1 |

---

## 4. 30 秒项目介绍草稿（3 句话）

> **目标读者**：HR / 面试官 / 1 分钟内扫完 README 的人
> **结构**：项目是什么 → 解决什么 / 差异化 → 用户能带来什么

### 草稿（推荐）

> **agent-jojo** 是我用 1 个月从零搭建的企业级 AI Agent 平台：FastAPI 后端 + Streamlit 前端 + 多模型智能路由（优先级 / 加权 / 熔断 / 自动降级）+ 文档 RAG（向量 + BM25 + RRF 混合检索）+ 完整的 ReAct / Plan-and-Execute / Reflection Agent 编排骨架。 相比直接调 OpenAI API 的 demo，它按生产标准做了分层、依赖倒置、韧性设计（熔断 + 限流 + 重试）和 SSE 流式响应；6 个 LLM 集成坑（key 路由 / 协议兼容 / shell env 优先级等）全部沉淀为可复用的工程实践。 9 年前端 + 软考高级架构师 + 1 个月 AI Agent 全栈实战——我既能写 React / 组件化体系，也能把 FastAPI / Python / 向量库 / 编排器链路跑通。

### 备用（更短 / 更口语）

> 这是我 1 个月从零搭的企业级 AI Agent 平台：FastAPI + Streamlit + 多模型智能路由（熔断 / 降级 / 优先级 / 加权）+ 文档 RAG（向量 + BM25 混合）+ ReAct/Plan-and-Execute 编排骨架。  
> 核心差异化：我用软考高级架构师学到的"分层 + 依赖倒置 + 韧性设计"把代码组织成可单测、可替换的生产骨架；6 个 LLM 集成踩坑全部沉淀成文档。  
> 我是 9 年前端 + 1 个月 AI Agent 实战，定位"前端 + AI Agent 全栈"——既能写 React 也能把 LLM 链路跑通。

### 核心词云（HR 第一眼抓的）

- **多模型智能路由 / 熔断降级**（简历第 130 行 + 路由策略文档呼应）
- **ReAct / Plan-and-Execute / Reflection 编排**（简历"AI Agent 编排平台"呼应）
- **生产级骨架 / 分层 / 依赖倒置**（呼应软考高级架构师）
- **6 个 LLM 踩坑沉淀**（实战经验）
- **9 年前端 + 1 个月 AI Agent 全栈**（差异化）

---

## 5. 下一步行动建议（按优先级 + 投入产出比排序）

### 第 1 周（P0 必做，5 件事）

| # | 任务 | 产出 | 投入 |
| --- | --- | --- | --- |
| 1 | 写 `docs/LESSONS_LEARNED.md`（6 节踩坑） | 1 篇实战经验文档 | 2-3h |
| 2 | 写 `docs/ai_model_routing_design.md`（路由策略 + trade-off 表） | 1 篇设计文档（简历点名） | 3-4h |
| 3 | 写 4 个核心单测（ModelRouter / CircuitBreaker / IntentRecognizer / Orchestrator） | `tests/` 目录 + pytest 跑通 | 4-5h |
| 4 | 加 GitHub Actions CI（ruff + mypy + pytest） | `.github/workflows/ci.yml` | 1-2h |
| 5 | 重写 README 第 1-2 节：30 秒定位 + 全栈架构图 + 设计原则 | README 改版 | 3-4h |

**预期效果**：HR 30 秒看完 README + 踩坑 + 路由设计，5 分钟内能 verify CI 绿 + 4 个单测跑过——这是 1 个月内最容易出活、最有说服力的 5 件事。

### 第 2 周（P0 收尾 + P1 启动）

| # | 任务 | 投入 |
| --- | --- | --- |
| 6 | 把 RAG + Orchestrator 接入 chat 路由（解决 2 段死代码） | 6-8h |
| 7 | 修文档上传写 Milvus（ETL 回调 + vector_id 回填） | 2-3h |
| 8 | 写架构决策记录 docs/adr/0001-0005.md（呼应软考架构师） | 3-4h |
| 9 | 首次 git commit + 打 v0.1.0 tag | 1h |

### 第 3-4 周（P1 加分项）

| # | 任务 | 投入 |
| --- | --- | --- |
| 10 | API Key 鉴权 + slowapi 限流 | 4-6h |
| 11 | 写性能 benchmark 脚本（locust 或自写 Python 压测），输出 RPS / P99 / token 成本对比表 | 4-5h |
| 12 | Streamlit 加 "模型路由实时面板" + "trace 可视化" 页（前端差异化） | 4-6h |
| 13 | 准备 demo 数据 + 截 3 张项目截图 | 2h |
| 14 | 写 Project Story 短文 + 录 60 秒演示 GIF | 2-3h |

### 不要做的事（保命清单）

- ❌ 不要做 K8s 部署
- ❌ 不要拆微服务
- ❌ 不要写多语言 SDK
- ❌ 不要追求 100% 测试覆盖率（核心 4 个就够）
- ❌ 不要重写 UI（Streamlit 够用，差异化靠 "实时面板 + trace 可视化" 这两个新页）

---

## 6. 体检表汇总（给 PM/教练看）

| 维度 | 当前分（0-10） | 目标分（1 个月内） | 关键差距 |
| --- | --- | --- | --- |
| 文档 | 4 | 8 | 缺 LESSONS_LEARNED / ai_model_routing_design / 全栈架构图 / 设计原则 |
| 代码质量 | 5 | 7 | 零测试 / 无 CI / RAG+Orchestrator 死代码 / 文档上传不写向量库 |
| 工程化 | 7 | 8 | 熔断 + 重试 + 多模型路由做得很扎实；缺 benchmark / rate limit / auth |
| 差异化 | 4 | 7 | 前端 Streamlit 简陋；缺全栈架构图 / 设计原则 / 前端差异化 demo 页 |
| **加权平均** | **5.0** | **7.5** | — |

> **当前定位**：跑得起来的"工程骨架"（5 分）
> **目标定位**：跑得起来 + 看得出"实战经验" + 看得出"前端 + AI Agent 全栈"的简历作品（7.5 分）
> **不追求 9 分**：1 个月内做不到 9 分；7.5 分配合简历"前端转 AI 实战学习者"定位，已经能进大厂面试池。

---

## 7. 附录：已读代码清单（证明确实读了）

- `app/main.py`（39 行）
- `app/config.py`（50 行）
- `app/api/routes/{chat,document,health}.py`（共 314 行）
- `app/core/agent/{orchestrator,planner,react_agent,reflection}.py`（共 1172 行）
- `app/core/rag/{retriever,reranker,generator}.py`（共 526 行）
- `app/core/memory/{short_term,long_term,manager}.py`（共 395 行）
- `app/core/intent/recognizer.py`（112 行）
- `app/core/tools/{base,registry,router,builtin/*}.py`（共 ~430 行）
- `app/infrastructure/llm/{model_router,circuit_breaker,types}.py`（共 346 行）
- `app/infrastructure/{vectordb,cache,database,trace}/*.py`（共 ~620 行）
- `app/etl/{parser,chunker,pipeline}.py`（共 274 行）
- `web.py`（144 行）
- `docker-compose.yml`（108 行）
- `pyproject.toml`（63 行）
- `.env.example`（28 行）
- `README.md`（248 行）
- `OPTIMIZATION_TODO.md`（84 行）
- `docs/orchestrator-guide.md`（222 行）
- `jose_ai_pd_v2.md`（139 行）
- 全量 `find app -name "*.py" | xargs wc -l`（4659 行汇总）
- `git log`（main 分支 0 commit 状态）
- `ls -la .github/ .harness/`（确认 CI / harness 缺失）

**总计**：约 9400 行（代码 + 文档 + 配置）已经过体检。
