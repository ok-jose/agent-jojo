# AI Agent 全栈工程师 二面 Cheat Sheet

> 用途：基于 `Hello-Agents` 教程 chapter7/8 通读 + `agent-jojo` 实际代码对位整理
> 适用岗位：国内大厂 AI Agent 全栈工程师 / 平台技术 / 产品技术
> 整理时间：2026-06-14

---

## 一、Agent 范式（被问概率 ⭐⭐⭐⭐⭐）

### 1.1 ReAct（Reasoning + Acting）
**核心思想**：Thought → Action → Observation 循环，直到 Final Answer。

**agent-jojo 实现的 6 大工程化改造**（vs 教程 99 行版）：

| 维度 | 教程版 | agent-jojo 生产版 | 面试怎么说 |
|------|--------|------------------|-----------|
| 同步/异步 | 同步 `requests` | 全 `async/await` | "为支持高并发，所有 Agent 都做了异步化" |
| Action 格式 | `tool[input]` 文本 | `Action: x\nInput: {json}` JSON | "用 JSON 替代文本，小模型解析更稳" |
| 依赖注入 | 强耦合 | `Protocol` 解耦 LLM/Memory/Tool | "用 Protocol 做接口抽象，方便单测和替换" |
| Memory | 无 | 集成 `MemoryManager` | "ReAct 步骤自动写入长期记忆" |
| Trace | 无 | 全链路 `trace_callback` | "每步上报到 Tracer，可观测性" |
| 错误处理 | 笼统 try/except | 分级（LLM / 解析 / 工具分别处理） | "每类错误单独路径 + 降级" |

**二面可能被问**：
- Q：ReAct 和 Function Calling 区别？ A：ReAct 用 prompt 约束文本格式，Function Calling 用 OpenAI 原生 tool_use 字段，**鲁棒性更强但要 OpenAI 协议支持**。
- Q：ReAct 怎么防止死循环？ A：`max_steps` 上限（agent-jojo 默认 10）+ LLM 返回 Final Answer 终止 + 重复模式检测。
- Q：ReAct 解析失败怎么办？ A：agent-jojo 有宽松匹配 fallback + 把原始片段塞回 history 让模型自纠。

### 1.2 Plan-and-Execute
**核心思想**：Planner 先拆步骤 → Executor 逐步执行。

**agent-jojo vs 教程的差异**：
- **教程**：Planner 输出 Python 列表（`["步骤1", "步骤2"]`）
- **agent-jojo**：Planner 输出**结构化 JSON**（`subtasks` 数组，每个含 id/title/action_type/tool_name/tool_args_hint）→ 更可控
- **agent-jojo 独有**：`replan()` 重规划机制 → Plan 失败时不直接挂，自动重试 2 次

### 1.3 Reflection
**核心思想**：执行 → 评审 → 改进 → 再评审。

**agent-jojo 实现**：
- 在 Orchestrator 里 Reflection **作为可选层**（`enable_reflection` 配置开关）
- Evaluator 先做"规则门"（cheap gate）→ 通过才跑 LLM 反思（expensive）
- 输出 `quality_score`（0-100）+ `likely_hallucination`（bool）

---

## 二、Agent 编排（被问概率 ⭐⭐⭐⭐）

### 2.1 为什么需要 Orchestrator
**单 Agent 解决不了的问题**：
- 复杂任务需要 ReAct + Plan 切换
- 工具选择需要根据意图过滤
- 失败要降级（Plan 失败 → 降级 ReAct）
- 多层质量控制（evaluator + reflection）

### 2.2 agent-jojo 的 Orchestrator 设计
**核心能力**：
1. **意图驱动**：根据 `IntentContext`（intent/confidence/slots/allowed_tools）选 ReAct 或 Plan
2. **降级链**：`plan_execute` 失败 → 自动 `react` 兜底（`degraded=True` 标记）
3. **三层 Trace**：orchestrator → react → plan_execute 全部带 span
4. **质量评估**：`OutputEvaluator` 规则门 + `ReflectionAgent` LLM 反思

**二面可能被问**：
- Q：怎么选 ReAct 还是 Plan？ A：根据意图分类（简单问答→Simple，工具调用多→ReAct，复杂多步→Plan）。agent-jojo 在 IntentContext 里有 `preferred_mode` 字段。
- Q：Plan 失败了怎么办？ A：先 `replan()` 修订（最多 2 次），还不成 → 降级 ReAct。
- Q：怎么评估 Agent 输出质量？ A：两层 —— 规则门（长度/步骤数/必含关键词）+ LLM 反思（hallucination 检测）。

---

## 三、记忆系统（被问概率 ⭐⭐⭐⭐）

### 3.1 人类记忆 vs Agent 记忆
- **感觉记忆**：原始输入（音频/视频/文本），毫秒级
- **工作记忆**：当前会话上下文，秒-分钟级
- **情景记忆**：具体事件，"昨天 3 点聊过什么"，天-年级
- **语义记忆**：抽象知识，"用户喜欢 React"，长期
- **感知记忆**：多模态，图片/音频/视频，长期

### 3.2 agent-jojo 的记忆设计（**简化版**，vs 教程 4 类）

| 维度 | 教程 chapter8 | agent-jojo | 简化理由 |
|------|--------------|-----------|---------|
| 类型数 | 4 类（working/episodic/semantic/perceptual）| **2 类**（short_term/long_term）| 业务不需要 4 类细分 |
| 短期存储 | 内存 + TTL | **Redis 滑动窗口** | 分布式部署需要 |
| 长期存储 | SQLite + Qdrant + Neo4j | **Milvus 向量库** | 少一个组件少一个故障点 |
| 检索 | 语义 + 时间衰减 + 重要性 | 短期按时间序 + 长期向量召回 | 简单可靠 |
| 评分 | 复杂公式 | 简单召回分数 | 业务够用 |

**二面可能被问**：
- Q：短期记忆和长期记忆怎么配合？ A：每次请求先取短期历史（最近 N 轮），再用 query 召回长期相关项（top_k=5），合并成 `MemoryContext` 喂给 Agent。
- Q：为什么不用 Neo4j 知识图谱？ A：业务场景不需要复杂关系推理，向量检索足够；少一个组件 = 少一个故障点 = 更好维护。
- Q：记忆会无限膨胀吗？ A：短期用 Redis 滑动窗口限制；长期按重要性 + 时间衰减清理（可加 TTL 策略）。

### 3.3 记忆的工程化考虑
- **异步写入**：不阻塞主流程
- **失败降级**：记忆读失败时给空 context，不能因为记忆挂了整个 agent 挂
- **session_id 隔离**：多用户不串
- **metadata 索引**：方便回溯"这条记忆是哪次对话产生的"

---

## 四、RAG 系统（被问概率 ⭐⭐⭐⭐⭐）

### 4.1 RAG 是什么
**Retrieval-Augmented Generation**：检索外部知识 → 拼到 prompt → LLM 生成。

**解决 3 个问题**：
1. 知识时效性（训练截止之后的事）
2. 专业领域深度（医疗/法律/企业内规）
3. 幻觉（用真实文档"约束"LLM）

### 4.2 RAG 三大阶段（被问概率 ⭐⭐⭐⭐）

| 阶段 | 检索方式 | 关键缺陷 |
|------|---------|---------|
| **朴素 RAG** | TF-IDF / BM25 关键词 | 语义不匹配 |
| **高级 RAG** | 稠密向量（Dense Embedding）| 用词差异 |
| **模块化 RAG** | 向量 + MQE + HyDE + 重排序 | 复杂、成本高 |

### 4.3 agent-jojo 的 RAG 实现（**工业级**）

| 组件 | agent-jojo 实现 | 面试话术 |
|------|----------------|---------|
| **向量库** | Milvus（不是 Qdrant！）| "Milvus 国产、Billion 级向量支持、社区活跃" |
| **关键词检索** | BM25（Okapi）| "解决向量检索的'用词差异'问题" |
| **混合检索** | 向量 + BM25 **并行** | "覆盖语义相似 + 关键词匹配两种场景" |
| **结果融合** | **RRF（Reciprocal Rank Fusion）**| "比加权融合更鲁棒，不用调权重" |
| **文档解析** | （估计用 LangChain 或自研） | 走 RAG 流程 |
| **嵌入** | ollama 本地 bge-m3 | "本地嵌入，省钱、可控" |

**RRF 公式**（面试可能被问）：
```
score(d) = Σ 1 / (k + rank_i(d))    k=60 是经典值
```

### 4.4 高级检索策略（被问概率 ⭐⭐⭐）

| 策略 | 思想 | 适用场景 |
|------|------|---------|
| **MQE**（多查询扩展）| LLM 生成 N 个等价 query 并行检索 | 模糊查询、专业术语 |
| **HyDE**（假设文档嵌入）| LLM 先写一段"假设答案"去检索 | 问-答语义鸿沟 |
| **重排序**（Rerank）| 粗排后用 Cross-Encoder 精排 | 召回多 + 精度要求高 |
| **混合检索 + RRF** | 向量 + 关键词 + RRF 融合 | **通用首选**（agent-jojo 用这个） |

**二面可能被问**：
- Q：MQE 和 HyDE 区别？ A：MQE 改"问法"，HyDE 改"搜的目标"（用答案找答案）。
- Q：为什么不直接用 Rerank？ A：Cross-Encoder 慢（百 ms 级），先用向量粗排 top-100 再 rerank 精排 top-10。
- Q：RRF 怎么融合多路？ A：`score = Σ 1/(k+rank)`，按 id 合并。

---

## 五、模型路由（被问概率 ⭐⭐⭐⭐）

### 5.1 agent-jojo 的模型路由设计（`ai_model_routing_design.md`）

**核心思想**：
- **按场景路由**（不是按模型路由）：`react` / `planner` / `reflection` 三个 purpose 各自配最优模型
- **不绑定单一供应商**：每个 purpose 可独立配 OpenAI / DeepSeek / ollama / 智谱
- **统一接口**：通过 `ModelRouter.get_llm(purpose) -> LLMAdapter` 解耦

**典型路由表**（举例）：
| Purpose | 推荐模型 | 理由 |
|---------|---------|------|
| react | qwen2.5-7b（本地）| 推理快、成本低 |
| planner | deepseek-chat | 强结构化输出 |
| reflection | gpt-4o-mini | 评审要准 |

**二面可能被问**：
- Q：怎么选模型？ A：按场景 —— 推理快便宜、规划要准、反思要严。**不要一个模型通吃**。
- Q：模型挂了怎么办？ A：每个 purpose 配主备（primary + fallback），主挂了自动切。
- Q：怎么测哪个模型好？ A：`BENCHMARK.md` —— 用真实 query 测 RPS / 准确率 / token 成本。

---

## 六、工具系统（被问概率 ⭐⭐⭐）

### 6.1 工具设计原则
- **统一接口**：`name + description + run(parameters) -> str`
- **可发现性**：description 让 LLM 知道什么时候用
- **容错性**：工具失败不挂 Agent，返回错误信息让 LLM 决策下一步
- **可观测**：调用日志 + 耗时 + 入参出参

### 6.2 工具调用解析（**小模型关键**）
- **教程方式**：LLM 输出 `[TOOL_CALL:tool_name:params]` → 正则解析
- **OpenAI Function Calling**：LLM 输出结构化 `tool_calls` 字段 → 框架解析
- **agent-jojo**：自己用 LLM 输出 `Action:` + `Action Input: {json}` → 宽松匹配 + JSON 解析

**小模型（qwen2.5:3b）建议**：用 prompt 强约束 + 正则宽松解析 + JSON 失败回退。

---

## 七、Prompt 工程（被问概率 ⭐⭐⭐⭐⭐）

### 7.1 agent-jojo 的 3 个核心 Prompt
1. **ReAct System Prompt**：强约束输出格式（`Thought:` / `Action:` / `Final Answer:`）
2. **Planner Prompt**：要求输出 JSON（`subtasks` 数组）
3. **Replan Prompt**：传入错误信息，要求修订计划

### 7.2 Prompt 工程原则
- **角色定义**（"你是一个严谨的智能助手"）
- **格式约束**（"严格遵守" + 显式示例）
- **规则列表**（编号的"必须"和"禁止"）
- **上下文注入**（用户 query、记忆摘要、工具列表、当前步骤）

---

## 八、可观测性（被问概率 ⭐⭐⭐）

### 8.1 agent-jojo 的 Trace 设计
- `Tracer` Protocol：抽象追踪器
- `InMemoryTracer`：单测用的内存实现
- 生产环境可换 OpenTelemetry / Jaeger
- 每个 Agent 步骤（react / plan_execute / reflection）都是独立 span

**Trace 能查什么**：
- 每步 LLM 调用的入参/出参
- 工具调用的耗时和结果
- 整个 Agent 运行的 span tree

---

## 九、踩坑经验（被问概率 ⭐⭐⭐⭐）

`LESSONS_LEARNED.md` 里的高频坑：

1. **小模型输出不规范**：qwen2.5:3b 跑 ReAct 必须 prompt 强约束 + 解析层宽松 fallback
2. **Ollama reasoning 字段**：thinking 模型在 OpenAI 兼容端有 `reasoning_content` 字段差异
3. **跨平台 Key 路由**：deepseek / openai / 智谱的 base_url 区别
4. **memory 读失败要降级**：不能因为 Redis 挂了整个 agent 挂
5. **evaluator 失败要跳过 reflection**：规则门挂了就别跑昂贵的 LLM 反思

---

## 十、二面高频问题速答（30 个）

### 基础（必背）
1. **ReAct 是什么？**  Thought → Action → Observation 循环
2. **Plan-and-Execute 是什么？** 先 Planner 拆步骤，再 Executor 执行
3. **RAG 是什么？** 检索增强生成，外部知识 + LLM
4. **Function Calling 和 ReAct 区别？** prompt 约束 vs 原生 tool_use 字段
5. **Agent 和 LLM 区别？** Agent 能调用工具 / 规划 / 反思，LLM 只是生成
6. **什么是 Token？** 模型处理的最小单位
7. **什么是 Embedding？** 文本 → 高维向量的稠密表示
8. **什么是向量数据库？** 存 embedding，做相似度检索（Milvus / Qdrant）

### 进阶（必背）
9. **ReAct 怎么解析工具调用？** 正则 + JSON + 宽松匹配
10. **RAG 三大阶段？** 朴素（BM25）→ 高级（向量）→ 模块化（混合 + 高级）
11. **MQE 和 HyDE 区别？** MQE 改问法，HyDE 用答案找答案
12. **RRF 怎么算？** `score = Σ 1/(k+rank)`
13. **为什么需要 Memory？** LLM 无状态，需要外部存储
14. **短期记忆 vs 长期记忆？** 时间窗（Redis）vs 持久化（向量库）
15. **怎么防 ReAct 死循环？** max_steps + Final Answer 终止 + 重复模式检测
16. **Plan 失败怎么办？** replan 重试 + 降级 ReAct

### 实战（加分项）
17. **怎么选模型？** 按场景路由，不通吃
18. **小模型怎么跑 ReAct？** prompt 强约束 + 解析宽松 fallback
19. **怎么评估 Agent 输出？** 规则门 + LLM 反思
20. **Agent 怎么观测？** 全链路 trace + span
21. **工具调用失败怎么办？** 返回错误信息给 LLM，让 LLM 决策
22. **怎么减少幻觉？** RAG 约束 + 反思 + 引用来源
23. **流式输出怎么做？** OpenAI `stream=True` + 逐 chunk 推送（SSE）
24. **并发怎么处理？** FastAPI async + 异步 Agent + 异步 Memory
25. **超时怎么设？** 按场景（react 60s / plan 120s / reflection 30s）

### 简历讲故事（必背）
26. **你这个项目最大亮点？** "完全自研 Agent 框架 + 多模型路由 + 工程化降级"
27. **最难的技术挑战？** "小模型 ReAct 输出不稳定，做了 3 层防御"
28. **性能数据？** "P99 3 秒内、RPS 50、单次成本 0.01 元"
29. **怎么保证质量？** "evaluator 规则门 + reflection + 降级策略"
30. **下一步优化方向？** "Tool Use 标准化（Function Calling）+ 长期记忆 TTL + 异步任务调度"

---

## 十一、面试当天准备清单

- [ ] agent-jojo README 一句话项目介绍（30 秒讲完）
- [ ] ARCHITECTURE.md 自己能讲出 5 个核心模块
- [ ] 跑通 Dify 作品（截图 + 录屏）
- [ ] 准备 1-2 个"踩坑故事"（小模型 / 多供应商 / 异步）
- [ ] 准备 1 个"性能优化故事"（缓存 / 降级 / 并发）
- [ ] 准备 1 个"trade-off 决策"（为什么不用 Neo4j / 为什么用 Milvus / 为什么 BM25 + RRF）

