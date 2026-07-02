# agent-jojo 心智地图

> **用法**：几天后再看代码觉得陌生，先扫这个文档 10 分钟回神；面试前挑几个模块的「面试话术」段，对着墙讲一遍。
>
> **读法**：每模块三段式 = **是什么 / 为什么这么设计 / 面试怎么讲**。前两段是知识，第三段是话术。代码细节请直接看模块源码 + commit message。

---

## 模块速查表

| # | 模块 | 路径 | 一句话 | 简历价值 |
| - | --- | --- | --- | --- |
| 1 | Harness Engine 整体 | `app/core/agent/*` | 从 query 到 Final Answer 的五条流水线 | 定位 |
| 2 | AgentOrchestrator | `app/core/agent/orchestrator.py` | plan→react 自动降级 | ⭐ |
| 3 | ReAct / Planner | `app/core/agent/{react_agent,planner}.py` | 逐步推理 vs 拆子任务 | ⭐ |
| 4 | ToolRegistry | `app/core/tools/{base,registry,router}.py` | Schema 校验 + 名称路由 |  |
| 5 | IntentRecognizer | `app/core/intent/recognizer.py` | 关键词树形分类 + 置信度 |  |
| 6 | **OutputEvaluator** | `app/core/agent/evaluator.py` | 8 维规则化打分 + cheap gate | ⭐⭐ |
| 7 | ReflectionAgent | `app/core/agent/reflection.py` | LLM 审查 quality/hallucination | ⭐ |
| 8 | Memory | `app/core/memory/*` | 短期窗口 + 长期向量召回 | ⭐ |
| 9 | Tracer | `app/infrastructure/trace/tracer.py` | trace_id + span + event | ⭐⭐ |
| 10 | ModelRouter + Breaker | `app/infrastructure/llm/*` | 多模型降级 + 熔断 | ⭐ |
| 11 | EvaluatorSettings | `app/config.py` | 嵌套配置 mode=before trick |  |
| 12 | 业务 Agent HR/CS | `app/agents/{hr_agent,cs_agent}/` | 业务层落地 + Prompt + Tools | ⭐ |

---

## 1. Harness Engine 整体

**是什么**：项目不是 LLM 调用 demo，而是一个完整的 Agent 运行时。Query 进来依次经过意图分发 → 推理循环（ReAct 或 Plan-Execute）→ 工具调用 → 规则评估 → LLM 反思 → Final Answer。

**为什么这么设计**：LLM 单独跑会幻觉/失控，必须有边界。Engine 思路 = 把 LLM 当不可靠函数，外面包"调度 + 校验 + 兜底"四层。这套架构直接抄 LangChain/LlamaIndex，但自己实现一遍 = 简历差异化（不是用 SDK 调包）。

**面试怎么讲**：*"agent-jojo 是一个从零搭的 Agent Harness Engine，把 LLM 当不可靠函数，外面包意图分发、推理循环、规则评估、LLM 反思四层边界，而不是直接调 OpenAI API。"*

---

## 2. AgentOrchestrator（plan→react 降级）⭐

**是什么**：根据 IntentRecognizer 给出的 `preferred_mode` 选 ReAct 或 Plan-Execute，Plan-Execute 跑挂了自动降级到 ReAct 并打 `degraded=True` 标记。

**为什么这么设计**：Plan-Execute 适合复杂多步任务，但小模型解析 plan 容易挂；ReAct 鲁棒但容易绕圈。降级链路 = 让两种模式互补，又不浪费已经算好的 plan。

**面试怎么讲**：*"Orchestrator 是双模式入口，Plan 失败自动降级 ReAct 并标记 degraded。Evaluator 给降级扣 10 分，让你在 trace 里一眼能看出这次回答是不是降级出来的。"*

---

## 3. ReAct / Planner Agent（推理循环）⭐

**是什么**：ReAct = 单循环 Thought→Action→Observation，Planner = 先拆 subtask 再逐个 ReAct。

**为什么这么设计**：ReAct 实现简单、鲁棒，适合短任务；Planner 适合需要预先规划的多步任务（比如"先查 A 再用 A 的结果查 B"）。两条路并存 = Orchestrator 自由调度。

**面试怎么讲**：*"ReAct 是 Thought-Action-Obs 单循环 30 步兜底；Planner 是先拆 subtask 再逐个执行，适合有依赖关系的任务。两者都用同一个 ToolRegistry。"*

---

## 4. ToolRegistry / Router

**是什么**：所有工具注册到 Registry，ToolRouter 按名字查 + Schema 校验 + 异常捕获，工具不存在时返回"提示换工具"而不是崩。

**为什么这么设计**：LLM 调用工具的最大坑是**幻觉工具名 / 参数类型不对**。Registry + Schema = 把校验从 prompt 层下沉到运行时。代价：每次都要校验，但对 Agent 项目值得。

**面试怎么讲**：*"Tool 走 Registry 单点注册，Router 按名查 + JSON Schema 校验 + 异常包装，幻觉工具名直接返回'该工具不存在'。所有 Tool 对 ReAct 和 Planner 共享。"*

---

## 5. IntentRecognizer

**是什么**：关键词树形分类（greedy match），输出 intent + 置信度 + 槽位（数字、单位等）。

**为什么这么设计**：不是所有 query 都该走 Agent Loop。短查询 → 走 fast path 节省 token。关键词规则比小模型分类快 100 倍且可解释。**已知坑**：数字 regex 不支持负数（"零下 5 度"会被切成 `["5"]`，负号丢）。

**面试怎么讲**：*"意图识别走关键词树形匹配 + 置信度，置信度低触发澄清。槽位提取用 regex 提前抓数字/单位，省 LLM 调用。代价是冷启动要人工维护词表。"*

---

## 6. OutputEvaluator（8 维打分 cheap gate）⭐⭐

**是什么**：规则化打分器，对每次 Agent 输出按 8 个维度加权（25+10+20+10+15+10-10-25=100）：
- 加分：answer_present(+25)、answer_length(+10)、no_error_phrase(+20)、step_count_ok(+10)、tool_parse_ok(+15)、success_flag(+10)
- 减分：degradation_pen(-10，plan→react 降级触发)、fallback_pen(-25，含 fallback 失败信号)

`hard_failed=True` 或 `score < pass_score` 时不再跑 LLM 反思（**省 token**）。

**为什么这么设计**：LLM 反思每次都要花 token + 2~5s，但**绝大部分 case 规则就能判 fail**（空答案、含 "I don't know"、超过 max_step）。cheap gate = 把便宜判断前置，省贵判断。

**面试怎么讲**：*"Evaluator 8 维加权打分作为 cheap gate，hard_failed 直接跳过 LLM 反思省 token。这是我设计的'分级防御'：规则便宜就先跑规则，实在判不了才上 LLM。比起无脑跑反思省 60%+ token。"*

**追问预案**：
- Q：为什么是 8 维不是 5 维？→ A：因为我想区分 hard fail（必须重跑）和 soft fail（反思就够），degradation 和 fallback 是两种不同信号
- Q：阈值怎么定的？→ A：`pass_score=70` 是经验值，文档化了；改阈值走 `EVAL__PASS_SCORE` env 不改代码

---

## 7. ReflectionAgent（LLM 反思）⭐

**是什么**：用 LLM 审查自己输出的 quality / hallucination / completeness，输出结构化 JSON。解析失败 → 保守评分（不全扣完）。

**为什么这么设计**：规则打不到"事实幻觉 / 答非所问"，必须 LLM 评；但 LLM 反思又贵又慢。所以**前置 cheap gate** = Evaluator（见上）。两层组合 = 既有速度又有深度。

**面试怎么讲**：*"反思层用 LLM 做语义级审查，三维度 quality/hallucination/completeness。JSON 解析失败走保守评分不全扣，是 LLM 输出不稳定的防御。"*

---

## 8. Memory（短期 + 长期）⭐

**是什么**：短期 = session 内的对话窗口（最近 N 轮）；长期 = 向量召回（用户历史 query 相似度匹配）。详见 `docs/MEMORY_RAG_NOTES.md`。

**为什么这么设计**：短期对话连不上 → 用户觉得 Agent 失忆；长期无召回 → 重复问相同问题体验差。两层组合 = 上下文连贯 + 个性化。

**面试怎么讲**：*"Memory 分两层：短期窗口保证对话连得上，长期向量召回让 Agent 记住用户历史偏好。短期用 deque、长期走 RAG 已有的向量库。"*

---

## 9. Tracer（可观测）⭐⭐

**是什么**：每次 Agent 调用生成 trace_id，下钻到每个 step 一个 span，每个 span 内有多个 event（tool_call / llm_response / error）。

**为什么这么设计**：Agent 项目最大痛点 = **调试**。LLM 输出不可预期，没 trace = 事后不知道哪一步挂的。Trace = Agent 项目的"日志"，比 Langfuse 轻但能讲清楚原理。

**面试怎么讲**：*"Tracer 自己实现，每个 query 一个 trace，下钻到 step 和 event 三个层级。比 Langfuse 轻，但能讲清楚 trace 设计原理。这是简历的差异化亮点——会搭 Agent 也会做可观测。"*

---

## 10. ModelRouter + CircuitBreaker（多模型降级 + 熔断）⭐

**是什么**：ModelRouter 按优先级试多模型（主力 → 备胎 → 本地兜底），CircuitBreaker 在某模型连续失败时熔断（CLOSED → OPEN → HALF_OPEN）。

**为什么这么设计**：单模型不稳，必须有降级；连续失败还硬试 = 浪费 5s 才发现挂。CircuitBreaker 来自传统后端模式（`app/infrastructure/llm/circuit_breaker.py`），借到 LLM 场景 = 体现工程化思维。**已知坑**：`__init__` 把 `recovery_timeout` 夹到 ≥ 0.1s，测试要 sleep 0.15s 才能跨过恢复窗口。

**面试怎么讲**：*"模型路由走主→备→本地三级降级，熔断器三态 CLOSED/OPEN/HALF_OPEN 借鉴传统后端模式但用在 LLM 场景，是工程化意识的体现。"*

---

## 11. EvaluatorSettings（嵌套配置 mode=before trick）

**是什么**：`Settings.evaluator` 是嵌套 `EvaluatorSettings`（env 前缀 `EVAL_`，嵌套字段用 `__` 分隔：`EVAL__PASS_SCORE=80`）。用 `@model_validator(mode="before")` 手动从 env 构造。

**为什么这么设计**：pydantic-settings v2 对 `default_factory` 的嵌套 Settings **不会**自动从环境变量注入。`mode="before"` = 在主 Settings 校验前手动构造嵌套实例，让 `EVAL__PASS_SCORE=80` 生效。

**面试怎么讲**：*"嵌套配置踩了 pydantic-settings v2 的坑——default_factory 不会注入 env。用 model_validator mode=before 手动构造，让 EVAL_ 前缀的 env 生效。"*

---

## 12. 业务 Agent HR/CS（落地层）⭐

**是什么**：业务 Agent 模板，HR 查薪资政策、CS 处理退换货。每个 Agent = Prompt（few-shot 中文）+ Tools（业务 API 桩）+ BaseAgent 基类。

**为什么这么设计**：Engine 是平台，业务 Agent 是验证平台能落地的"演示应用"。HR/CS 都是国内业务常见场景，懂的人一看就明白，比"通用聊天机器人"具体。**已知坑**：业务 Agent prompt 含大量中文 few-shot，ruff E501 单独放宽。

**面试怎么讲**：*"在 Engine 之上落地了 HR 和 CS 两个业务 Agent，验证平台能力。每个 Agent 是 Prompt + Tools + BaseAgent 三件套，可以快速复制新场景。"*

---

## 哪些决策 AI 拍的板（你需要自己想清楚）

下面这些决策我替你拍的板，简历面试时如果被追问"为什么"会露馅：

| 决策 | 我当时怎么想 | 你需要想清楚的 |
| --- | --- | --- |
| Evaluator 8 维权重 | 25/10/20/10/15/10 是凭"哪个信号最致命"估的 | 是不是合理？是不是该让业务方定？ |
| `pass_score=70` | 经验值 | 70 怎么来的？不同业务应该不同吧？ |
| Plan→react 降级（不是反过来） | Plan 失败兜底用 ReAct | 为什么不反过来？ReAct 失败也降级？ |
| `mode="before"` 而不是 `default_factory` | 踩了 v2 的坑后改的 | v1 和 v2 嵌套配置的官方推荐姿势是？ |
| Memory 短期 deque + 长期 RAG | 业内常见分层 | 还有别的方案吗（Redis？SQLite？） |
| 业务 Agent 选 HR/CS | 国内大厂常见，HR 我懂一点 | 为什么不是更性感的"代码助手"？ |
| Streamlit 而非 Vue | 轻量 + Python 全栈单语言 | 真要演示给面试官看够不够？ |

---

## 30 秒自我介绍（面试开场）

> *"agent-jojo 是我从零搭的 AI Agent 平台后端，1 个月实战学习 + 作品。核心是一个 Harness Engine，从 query 到 Final Answer 走意图分发 → 推理循环 → 工具调用 → 规则评估 → LLM 反思 五层流水线。已经落地的差异化点有三个：*
>
> 1. *OutputEvaluator 8 维打分作为 cheap gate 跳过 LLM 反思，省 60% token*
> 2. *plan→react 自动降级链路，Evaluator 扣分标记 degraded*
> 3. *自研 Tracer 三层级可观测 + 业务 Agent 通过 FastAPI 路由暴露（`/api/v1/agents/{hr,cs}/invoke`）*
>
> *我的简历叙事是：9 年前端 + 软考架构师 + 1 个月 AI Agent 全栈实战。"*

---

## 两条 API 入口并列（v0.2.1 闭环）

之前 README 升格成 Harness Engine 时，**业务 Agent 还没暴露成 FastAPI 路由**——只能从 Python 代码 / Streamlit / 测试里调用。v0.2.1 补上了。

```
外部调用方（Streamlit / curl / 业务端）
       │
       ├── 入口 A：POST /api/v1/chat          → 简单对话 + RAG（v0.1.0）
       │
       └── 入口 B：POST /api/v1/agents/{hr,cs}/invoke
                   → BaseBusinessAgent.run()
                     → match_intent → ReAct 循环 → Tool → Evaluator → response
                   配套：GET /api/v1/agents（列表）/ GET /api/v1/agents/{name}（元信息）
```

面试怎么讲：*"agent-jojo 暴露两条并列入口：chat 走简单对话 + RAG，agents 走完整 Harness Engine。两条线解耦，避免互相污染。"*

追问预案：Q：为什么不合并成一个入口？A：业务 Agent 单次调用 3~10s（ReAct 多步），chat 通常 <2s，协议和超时不同；合并会让前端难做差异化。