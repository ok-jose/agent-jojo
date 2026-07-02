# 业务 Agent 示例：HR 招聘 Agent（JoJo HR）

> 第 2 个业务 Agent 范例——用来**强证明**「harness engine 可复用」。
> 引擎层（app/core/* + app/infrastructure/*）在 HR Agent 实现期间 **0 行代码改动**。

---

## 1. 30 秒看懂：业务 Agent 怎么"挂"到 Harness Engine

```python
class HRAgent(BaseBusinessAgent):
    system_prompt: str = HR_SYSTEM_PROMPT     # ① 业务人设
    fallback_answer: str = "..."              # 兜底话术

    def build_tools(self) -> list[BaseTool]:  # ② 业务工具集
        return build_hr_tools()

    def match_intent(self, query: str):       # ③ 业务意图
        return match_intent(query)
```

**就这三件事**——其余的 ReAct 循环、ToolRegistry、ModelRouter、Evaluator、trace 全由 `BaseBusinessAgent` 公共骨架处理。

---

## 2. 复用证据

### 2.1 引擎层未改动

实现 HR Agent 期间，**引擎层 `app/core/` + `app/infrastructure/` 0 行业务代码新增**：

```bash
$ git diff --stat app/core/ app/infrastructure/ \
    $(git log --oneline -- app/agents/hr_agent/ | head -1)^..HEAD -- app/core app/infrastructure
# 空 diff
```

`BaseBusinessAgent` 跑在引擎接口（`BaseTool` / `ToolRegistry` / `OutputEvaluator`）之上，引擎层接口稳定，业务层不渗透。

### 2.2 业务层代码量（直接对比两个业务 Agent）

| 文件 | cs_agent（第一个） | hr_agent（第二个） | 说明 |
|---|---|---|---|
| `agent.py` | 51 行 | 28 行 | 业务 Agent 总装（继承 BaseBusinessAgent） |
| `prompt.py` | 93 行 | 123 行 | 人设 + 意图映射（业务量决定） |
| `tools.py` | 255 行 | 316 行 | 业务工具集（5 个 vs 4 个） |
| **小计** | **399 行** | **467 行** | |

> 第二个业务 Agent **没增加一行引擎代码**。cs_agent 时把 ReAct 循环、evaluator 装配、mock 工厂从 agent.py 抽到了 `_base/base_agent.py`（361 行），hr_agent 直接继承。

### 2.3 引擎与业务"再切一个 Agent"清单

切到"SQL Agent"或"编程 Agent"时：

| 改什么 | 在哪改 | 大小 |
|---|---|---|
| Prompt 人设 | 新 `prompt.py` | ~30-50 行 |
| 工具集 | 新 `tools.py` | 3-8 个 BaseTool |
| 意图分类 | 新 `prompt.py` | dict 增减 |
| Agent 类 | 新 `agent.py`（继承 BaseBusinessAgent）| ~25 行 |
| 引擎层 | **不动** | 0 行 |

---

## 3. HR Agent 设计

### 3.1 工具集

| 工具 | 业务用途 | 真实场景替换 |
|---|---|---|
| `search_candidates` | 简历库搜索（按 skill / min_years） | Elasticsearch / 招聘系统 API |
| `get_candidate_detail` | 看完整简历 | 招聘系统详情接口 |
| `schedule_interview` | 排面试（返回面试单） | 日历 API（飞书/Google）+ 招聘系统写接口 |
| `check_position_status` | 查岗位招聘进度 | 招聘系统 BI 接口 |
| `escalate_to_recruiter` | 转招聘 HR | 工单系统 API |

### 3.2 业务意图

| 意图 | 关键词 | 工具白名单 | 业务提示 |
|---|---|---|---|
| 安排面试 | 约面试 / 排面试 / 面试时间 | search + detail + schedule + escalate | 需同时确认 candidate_id + position_id + preferred_time |
| 转招聘 HR | 谈薪 / 背景调查 / 转 HR | escalate | 敏感话题一律转 |
| 查岗位进度 | 岗位 / 进度 / 招到几个 | check_position_status + search | 先用 ID 查 status |
| 搜候选人 | 候选人 / 简历 / 推荐 / 找人 | search + detail + schedule | 搜后用 detail 看 Top 1-2 完整简历 |

> 注意：定义顺序 = 匹配优先级。"约面试"必须排在"搜候选人"前面，否则"约"被"找人"先吃掉。

### 3.3 调用流程

```
用人经理问题
  ↓ match_intent()                       ← HR 业务层
  → BusinessIntent(allowed_tools, system_extra)
  ↓ HRAgent.run()                         ← 业务 Agent（继承 BaseBusinessAgent）
  → ReAct 循环                            ← 公共骨架（_base/base_agent.py）
    ├ ModelRouter.chat()                  ← 引擎 (app/infrastructure/llm/model_router.py)
    ├ ToolRegistry.get_tool().execute()   ← 引擎 (app/core/tools/registry.py)
    └ ...                                  ← 引擎 (Evaluator / Memory / Tracer)
  ↓ OutputEvaluator.evaluate()            ← 引擎 (app/core/agent/evaluator.py)
  → BusinessAgentResponse                 ← 业务响应
```

**HR 业务只关心**：prompt 怎么写、工具做什么、意图怎么分。
**引擎侧负责**：所有"机制"——ReAct 循环、模型路由、记忆、评估、可观测、mock LLM。

---

## 4. 用法

### 4.1 单测

```bash
uv run pytest tests/test_hr_agent.py -v
```

23 个用例：
- 工具业务逻辑（10 个：搜/详情/排面试/查岗位/转单）
- 意图匹配（6 个）
- 引擎集成（3 个：继承关系、工具注册、prompt 设置）
- 端到端 mock LLM（4 个：搜候选人/排面试/转 HR/查岗位）

### 4.2 用真实 ModelRouter 跑

```python
import asyncio
from app.agents.hr_agent.agent import HRAgent
from app.infrastructure.llm.model_router import ModelRouter, ModelConfig

router = ModelRouter(
    model_configs=[
        ModelConfig(
            model_id="gpt-4o-mini",
            api_key="sk-xxx",
            base_url="https://api.openai.com/v1",
        ),
    ]
)
agent = HRAgent(model_router=router)
resp = asyncio.run(agent.run("帮我们组推荐几个 Python 后端，3 年以上"))

print(f"意图: {resp.intent}")
print(f"答案: {resp.answer}")
print(f"用了工具: {resp.tools_used}")
print(f"评估: score={resp.evaluation.score} passed={resp.evaluation.passed}")
```

### 4.3 拓展：接 FastAPI

在 `app/api/routes/hr.py` 注入 `HRAgent` 单例，对外暴露 `/hr/chat`：

```python
from app.agents.hr_agent.agent import HRAgent

router = APIRouter(prefix="/hr", tags=["hr-recruit"])
agent: HRAgent  # lifespan 里构造

@router.post("/chat")
async def hr_chat(payload: HRChatRequest):
    resp = await agent.run(payload.message, session_id=payload.session_id)
    return {
        "answer": resp.answer,
        "intent": resp.intent,
        "tools_used": resp.tools_used,
        "evaluation": resp.evaluation.to_dict() if resp.evaluation else None,
    }
```

---

## 5. 简历怎么讲

> 在 agent-jojo Harness Engine 之上实现**第二个业务 Agent 范例"HR 招聘 Agent"**：
> - 5 个业务工具（搜候选人 / 查详情 / 排面试 / 查岗位 / 转 HR），全部基于引擎 `BaseTool` 协议
> - 4 类业务意图（安排面试 / 转 HR / 查岗位 / 搜候选人）通过关键词匹配决定工具白名单
> - 继承自 `BaseBusinessAgent` 公共骨架，**引擎层 0 行业务代码新增**——证明 harness engine 可复用
> - 23 个单测覆盖工具、意图、引擎集成与端到端 ReAct 流程
> 
> 业务 Agent 总代码 467 行；其中引擎适配层（继承 + 工厂）只 28 行，**96% 业务代码专注于业务本身**。

**关键词**：Harness Engine 复用、BaseBusinessAgent 公共骨架、BaseTool 协议、工具白名单、引擎层 0 改动、第二个业务 Agent 复用验证。
