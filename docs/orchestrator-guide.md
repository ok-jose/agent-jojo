# Agent 编排器指南

> 本文档详细说明 `app/core/agent/orchestrator.py` 的设计、组件与未来集成方式。

## 概述

`AgentOrchestrator` 是整个 Agent 系统的**调度中枢**，负责：

- 根据意图选择最优编排策略（ReAct / Plan-and-Execute）
- 管理会话级记忆与工具调用
- 全链路追踪
- 失败自动降级
- 可选的反思质量评估

## 当前状态

> **预留骨架，未接入业务**

编排器已完整实现，但 `chat.py` 当前直接调用 `ModelRouter` + `OpenAI`，走的是简化路径。待业务成熟后替换为编排器调用即可。

## 架构图

```mermaid
graph TB
    subgraph API[接入层]
        Chat[chat.py]
    end

    subgraph Core[编排器 orchestrator.py]
        Router[ModelRouter]
        Memory[MemoryManager]
        Tools[ToolRegistry]
        Tracer[Tracer]
    end

    subgraph Agents[子 Agent]
        ReAct[ReActAgent]
        Planner[PlannerAgent]
        Reflect[ReflectionAgent]
    end

    Chat --> Core
    Core --> Agents
    Agents --> LLM[LLM API]
    Agents --> Tools
    Agents --> Memory
```

## 核心组件

### Protocol 接口

编排器通过 5 个 Protocol 与外部交互，实现依赖倒置：

| Protocol             | 职责           | 关键方法                                                      |
| -------------------- | -------------- | ------------------------------------------------------------- |
| `OrchestratorConfig` | 配置读取       | `get(key, default)`                                           |
| `ModelRouter`        | 按场景获取 LLM | `get_llm(purpose)`                                            |
| `MemoryManager`      | 记忆存取       | `get_relevant()`, `append_turn()`                             |
| `ToolRegistry`       | 工具调用       | `list_tool_names()`, `invoke()`                               |
| `Tracer`             | 链路追踪       | `new_trace_id()`, `start_span()`, `end_span()`, `log_event()` |

### 数据结构

```python
@dataclass
class IntentContext:
    intent: str              # 意图标签
    confidence: float        # 置信度
    slots: Dict[str, Any]    # 槽位
    preferred_mode: Optional[OrchestrationMode]  # 建议编排模式
    allowed_tools: Optional[List[str]]           # 限制可用工具

@dataclass
class AgentResponse:
    answer: str              # 最终回答
    mode_used: str           # 实际使用的模式
    success: bool            # 是否成功
    trace_id: str            # 追踪 ID
    intent: IntentContext    # 意图上下文
    steps: List[Dict]        # 中间步骤记录
    reflection: Optional[ReflectionReport]       # 反思报告
    error: Optional[str]     # 错误信息
    degraded: bool           # 是否发生降级
```

## 执行流程

```
用户输入
    │
    ▼
┌─ 意图优先：intent.preferred_mode 覆盖用户指定 mode ─┐
│                                                      │
│  生成 trace_id，开启 span                             │
│                                                      │
│  ┌── mode == "plan_execute" ? ──┐                   │
│  │ 是                            │ 否                │
│  ▼                               ▼                   │
│  _run_plan_execute()         _run_react()            │
│  │                               │                   │
│  │ 失败且开启降级？              │                   │
│  │ 是 → fallback _run_react()   │                   │
│  │ 标记 degraded=True            │                   │
│  └───────────┬───────────────────┘                   │
│              ▼                                       │
│     得到 AgentResult                                  │
│              │                                       │
│     启用反思？── 是 → _run_reflection()               │
│              │                                       │
│              ▼                                       │
│     组装 AgentResponse，结束 span                     │
└──────────────────────────────────────────────────────┘
```

## 三种 Agent 模式

### ReAct — 逐步推理+行动

```
用户问题 → 思考 → 调用工具 → 观察 → 再思考 → ... → 最终答案
```

- 由 `ReActAgent` 执行
- 限制最大步数 `react_max_steps`（默认 10）
- 适合简单、直接的查询

### Plan-and-Execute — 先规划再执行

```
用户问题 → 生成计划（多个子任务）→ 逐个执行子任务 → 汇总结果
```

- 由 `PlannerAgent` 执行
- 支持重规划 `max_replan_attempts`（默认 2 次）
- 适合复杂、多步骤的任务
- **如果计划失败，降级回 ReAct**

### Reflection — 自我反思

```
原始问题 + 生成答案 → 质量评分 + 幻觉检测 → ReflectionReport
```

- 由 `ReflectionAgent` 执行
- 最低质量分 `reflection_min_quality`（默认 60）
- 不改变答案，只提供质量评估

## 配置参数

| 参数                             | 默认值 | 说明                        |
| -------------------------------- | ------ | --------------------------- |
| `enable_reflection`              | `True` | 是否启用反思阶段            |
| `fallback_react_on_plan_failure` | `True` | Plan 失败时是否降级到 ReAct |
| `react_max_steps`                | `10`   | ReAct 最大步数              |
| `max_replan_attempts`            | `2`    | Plan-and-Execute 重规划次数 |
| `reflection_min_quality`         | `60`   | 反思最低质量分              |

## 追踪事件

| 事件                                                         | 含义         |
| ------------------------------------------------------------ | ------------ |
| `orchestrator.start`                                         | 编排开始     |
| `react.begin` / `react.step` / `react.end`                   | ReAct 各阶段 |
| `planner.begin` / `planner.end`                              | 规划阶段     |
| `orchestrator.fallback`                                      | 降级切换     |
| `reflection.begin` / `reflection.end` / `reflection.skipped` | 反思阶段     |
| `orchestrator.error`                                         | 未捕获异常   |

## 未来集成示例

当需要将编排器接入 `chat.py` 时，替换当前的直接调用：

```python
# 当前方式（简化）
resp = await router_llm.chat(messages, model_preference=request.model, ...)

# 集成编排器后
from app.core.agent import AgentOrchestrator, IntentContext

# 构造编排器
orchestrator = AgentOrchestrator(
    config={"enable_reflection": True, "react_max_steps": 10},
    model_router=model_router,
    memory_manager=memory_manager,
    tool_registry=tool_registry,
    tracer=tracer,
)

# 执行编排
intent_ctx = IntentContext(
    intent=intent.intent,
    confidence=intent.confidence,
    slots={},
    preferred_mode="react",
)
result = await orchestrator.run(
    user_input=user_text,
    session_id=session_id,
    mode="react",
    intent=intent_ctx,
)

return ChatResponse(
    id=str(uuid.uuid4()),
    model="agent",
    content=result.answer,
    trace_id=result.trace_id,
    usage=None,
)
```

## 内置测试实现

编排器提供 `InMemoryTracer` 用于本地测试：

```python
from app.core.agent.orchestrator import InMemoryTracer

tracer = InMemoryTracer()
# tracer.events 记录所有追踪事件
```
