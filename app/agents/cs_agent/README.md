# 业务 Agent 示例：客服 Agent（JoJo CS）

> 这是一个**业务 Agent 范例**，用来演示"业务层"如何复用 `agent-jojo` 已经实现的 **Harness Engine**。
> 换业务时，**只改这一层**，引擎层不动。

---

## 1. 定位：业务 Agent vs Harness Engine

| 关注点 | 业务 Agent（这里） | Harness Engine（项目主体） |
|---|---|---|
| 内容 | "客服"业务：人设、工具、意图、话术 | 通用机制：ReAct 循环、ToolRegistry、ModelRouter、Memory、Evaluator |
| 例子文件 | `app/agents/cs_agent/*.py` | `app/core/agent/`、`app/infrastructure/` |
| 换业务时 | 整体换 / 复制一份改名 | **不动** |
| 测什么 | 业务规则、意图映射、工具数据 | 推理循环、路由、熔断、评估 |

> 简历故事线：**"实现了一个 Harness Engine，并基于它做了一个客服 Agent 作为业务示例"**。

---

## 2. 客服 Agent 的设计

### 2.1 工具集（业务相关）

| 工具 | 业务用途 | 真实场景替换 |
|---|---|---|
| `lookup_order` | 查订单状态、物流、ETA | 订单库 SQL / 订单微服务 |
| `modify_order` | 取消订单 / 改地址 | 订单系统写接口 |
| `faq_lookup` | 退换货/发票/会员等政策 | 政策文档 RAG 检索 |
| `escalate_to_human` | 创建工单转人工客服 | 工单系统 API |

### 2.2 业务意图 → 引擎配置

业务侧只定义"意图名、关键词、可用工具、给模型的小提示"。**引擎不关心这些名字**——它只接受 `IntentContext(allowed_tools=..., preferred_mode=..., extra_system=...)`。

```python
"转人工": {
    "keywords": ["人工", "投诉", "经理"],
    "preferred_mode": "react",
    "allowed_tools": ["escalate_to_human"],
    "system_extra": "用户主动要求转人工，直接调 escalate_to_human...",
}
```

> 注意：定义顺序 = 匹配优先级。"取消订单"必须排在"订单查询"前面，否则会被"订单"先吃掉。

### 2.3 怎么走 Harness Engine

```
用户问题
  ↓ match_intent()              ← 业务侧
  → IntentContext
  ↓ CustomerServiceAgent.run()  ← 业务 Agent 总装
  → ReAct 循环                  ← 引擎 (app/core/agent/react_agent.py)
    ├ LLM 调用                  ← 引擎 (app/infrastructure/llm/model_router.py)
    ├ 工具调用                  ← 引擎 (app/core/tools/registry.py)
    └ 记忆读写                  ← 引擎 (app/core/memory/manager.py)
  ↓ OutputEvaluator.evaluate()  ← 引擎 (app/core/agent/evaluator.py)
  → CSAgentResponse             ← 业务响应（含 evaluation 报告）
```

**业务侧只关心**：prompt 怎么写、工具做什么、意图怎么分类。
**引擎侧负责**：所有"机制"——推理循环、模型路由、记忆、评估、可观测。

---

## 3. 用法

### 3.1 单测

```bash
uv run pytest tests/test_cs_agent.py -v
```

18 个用例覆盖：工具业务逻辑、意图匹配、引擎集成、端到端 mock LLM。

### 3.2 用真实 ModelRouter 跑（需要 .env 配 OPENAI_API_KEY）

```python
import asyncio
from app.agents.cs_agent.agent import CustomerServiceAgent
from app.infrastructure.llm.model_router import ModelRouter, ModelConfig
from app.core.agent.evaluator import OutputEvaluator, EvaluatorConfig

router = ModelRouter(
    model_configs=[
        ModelConfig(
            model_id="gpt-4o-mini",
            api_key="sk-xxx",
            base_url="https://api.openai.com/v1",
        ),
    ]
)
agent = CustomerServiceAgent(
    model_router=router,
    evaluator=OutputEvaluator(EvaluatorConfig(pass_score=70)),
)

resp = asyncio.run(agent.run("我的订单 12345 啥时候到？"))
print(f"意图: {resp.intent}")
print(f"答案: {resp.answer}")
print(f"用了工具: {resp.tools_used}")
print(f"评估: score={resp.evaluation.score} passed={resp.evaluation.passed}")
```

### 3.3 拓展：接 FastAPI

在 `app/api/routes/` 加一个 `cs.py`：

```python
from fastapi import APIRouter
from app.agents.cs_agent.agent import CustomerServiceAgent

router = APIRouter(prefix="/cs", tags=["customer-service"])
agent: CustomerServiceAgent  # 在 lifespan 里注入

@router.post("/chat")
async def cs_chat(payload: CSChatRequest):
    resp = await agent.run(payload.message, session_id=payload.session_id)
    return {
        "answer": resp.answer,
        "intent": resp.intent,
        "tools_used": resp.tools_used,
        "evaluation": resp.evaluation.to_dict() if resp.evaluation else None,
    }
```

---

## 4. 改业务 / 换 Agent 的清单

要做"HR 招聘 Agent"、"SQL 生成 Agent"、"编程助手 Agent"等：

| 改什么 | 在哪改 | 大小 |
|---|---|---|
| Prompt 人设 | `prompt.py:CS_SYSTEM_PROMPT` | ~30 行 |
| 工具集 | `tools.py:build_cs_tools` | 4 个 BaseTool 子类 |
| 意图分类 | `prompt.py:CS_INTENT_MAP` | dict 增减 |
| 兜底话术 | `prompt.py:DEFAULT_INTENT_CONFIG` | 一行 |
| Agent 总装 | `agent.py:CustomerServiceAgent.__init__` | 几乎不用改 |
| 引擎层 | **不动** | — |

**预期改动量**：复制 `app/agents/cs_agent/` 整个目录 → 改名 `app/agents/hr_agent/` → 改 prompt/tools/意图 → 完毕。

---

## 5. 简历怎么讲这个

> 在 agent-jojo Harness Engine 之上实现**业务 Agent 范例"客服 Agent"**：
> - 设计 4 类业务工具（查订单/改订单/政策 FAQ/转人工），用 BaseTool 协议接入引擎 ToolRegistry
> - 业务侧定义 4 类意图（订单查询/订单修改/政策咨询/转人工），通过关键词映射决定工具白名单与 ReAct 模式
> - 18 个单测覆盖工具逻辑、意图匹配与端到端 ReAct 流程

**关键词**：业务 Agent、Harness Engine 复用、BaseTool、ToolRegistry、意图白名单、ReAct 模式选择。
