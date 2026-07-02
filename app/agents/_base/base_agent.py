"""业务 Agent 公共骨架（引擎侧 → 业务侧的中间层）。

封装所有"机制"细节：ReAct 循环、ToolRegistry、Evaluator、模型调用。
业务侧（cs_agent / hr_agent / ...）只需提供：
- 系统 prompt（人设 + 业务规则 + ReAct 协议）
- 工具集（BaseTool 子类列表）
- 业务意图 → 引擎配置 的映射（match_intent）

引擎层（app/core/* / app/infrastructure/*）代码完全不变。

为什么抽出来：
- 第一个业务 Agent（cs_agent）时，agent.py 里 ReAct 循环+evaluator+mock 共 350 行
- 第二个业务 Agent（hr_agent）时，应该只剩"prompt + tools + 意图" 3 个文件
- 这才是"harness engine 可复用"的最强证据 —— 直接看代码量对比
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.agent.evaluator import (
    EvaluationReport,
    EvaluatorConfig,
    OutputEvaluator,
)
from app.core.tools.base import BaseTool
from app.core.tools.registry import ToolRegistry
from app.core.tools.router import ToolRouter

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 引擎侧依赖协议（业务 Agent 不直接 import 引擎实现）
# ---------------------------------------------------------------------------
class ModelRouterLike(Protocol):
    """业务 Agent 期望的模型路由器接口。"""

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model_preference: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """返回对象需有 .content 字段。"""
        ...


# ---------------------------------------------------------------------------
# 业务配置 / 响应（业务 Agent 必填）
# ---------------------------------------------------------------------------
@dataclass
class BusinessIntent:
    """业务意图 → 引擎配置。"""

    name: str
    allowed_tools: list[str]
    system_extra: str = ""
    preferred_mode: str = "react"


@dataclass
class BusinessAgentResponse:
    """业务 Agent 对外响应。"""

    answer: str
    intent: str
    success: bool
    trace_id: str
    tools_used: list[str] = field(default_factory=list)
    evaluation: EvaluationReport | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


# ---------------------------------------------------------------------------
# ReAct 极简解析
# ---------------------------------------------------------------------------
def parse_react_step(text: str) -> tuple[str, str | None, dict[str, Any] | None, str | None]:
    """极简 ReAct 解析：(thought, action, action_input, final_answer)

    兼容真实 LLM 的常见不规范输出：
    - 全角逗号"，" / "：" / "，" 替代半角（中文小模型常见）
    - Action 与 Action Input 在同一行（用"，" 连接而非换行）
    - Action 后跟中文标点（如 "lookup_order，")
    - 多余的解释性前缀
    """
    # 1) 预处理：全角符号 → 半角；常见中文连接符处理
    raw = text.strip()
    raw = (
        raw
        .replace("，", ",")  # 全角逗号
        .replace("：", ":")  # 全角冒号
        .replace("；", ";")  # 全角分号
        .replace("（", "(")
        .replace("）", ")")
    )

    thought = ""
    m = re.search(r"Thought:\s*(.+?)(?=\n(?:Action:|Final Answer:)|\Z)", raw, re.S | re.I)
    if m:
        thought = m.group(1).strip()

    fm = re.search(r"Final Answer:\s*(.+)\Z", raw, re.S | re.I)
    if fm:
        return thought, None, None, fm.group(1).strip()

    # 2) Action 解析：取 Action: 后面到逗号/句号/换行/冒号为止的"第一个 token"
    am = re.search(r"Action\s*:\s*([^\s,，.。:：\n]+)", raw, re.I)
    if not am:
        return thought, None, None, None
    action = am.group(1).strip().rstrip(",，.。")

    # 3) Action Input 解析：找 { ... } 块
    im = re.search(r"Action\s*Input\s*:\s*(\{[\s\S]*?\})", raw, re.I)
    if im:
        # 同样把全角引号 / 单引号 / 中文括号 都转半角双引号
        json_text = im.group(1)
        json_text = (
            json_text
            .replace(""", '"').replace(""", '"')  # 全角双引号
            .replace("'", "'").replace("'", "'")  # 全角单引号
            .replace("（", "(").replace("）", ")")  # 全角括号
        )
        # Python 字典风格用单引号 (e.g. {'key': 'val'}) → 强转双引号
        if json_text.strip().startswith("{") and "'" in json_text and '"' not in json_text:
            # 用 ast.literal_eval 兜底：接受 Python 字典字面量
            import ast
            try:
                return thought, action, ast.literal_eval(json_text), None
            except (ValueError, SyntaxError):
                pass
        try:
            return thought, action, json.loads(json_text), None
        except json.JSONDecodeError:
            return thought, action, {}, None
    return thought, action, {}, None


# ---------------------------------------------------------------------------
# 业务 Agent 公共骨架
# ---------------------------------------------------------------------------
class BaseBusinessAgent:
    """业务 Agent 公共骨架——所有业务 Agent 的父类。

    业务侧只需重写 3 个方法/属性：
      - system_prompt: str        人设 + 业务规则 + ReAct 协议
      - build_tools() -> list     业务工具集
      - match_intent(q) -> (name, BusinessIntent)

    其余 ReAct 循环、工具调度、评估、trace 全部由基类处理。
    """

    # 业务侧必须填的 3 个属性
    system_prompt: str = ""
    fallback_answer: str = "抱歉，没理解您的问题。请换个说法。"

    def __init__(
        self,
        model_router: ModelRouterLike,
        evaluator: OutputEvaluator | None = None,
        max_steps: int = 8,
    ) -> None:
        if not self.system_prompt:
            raise ValueError("业务 Agent 必须提供 system_prompt")
        self._router = model_router
        self._evaluator = evaluator or OutputEvaluator(
            EvaluatorConfig(pass_score=70, max_answer_length=2000)
        )
        self._max_steps = max_steps

        self._registry = ToolRegistry()
        for tool in self.build_tools():
            self._registry.register(tool)
        self._tool_router = ToolRouter(max_tools=4)

    # ── 业务侧需实现 ──
    def build_tools(self) -> list[BaseTool]:
        """业务侧实现：返回业务工具列表。"""
        raise NotImplementedError

    def match_intent(self, query: str) -> BusinessIntent:
        """业务侧实现：把用户 query 映射到 BusinessIntent。"""
        raise NotImplementedError

    # ── 引擎侧（基类实现，业务侧不要动）──
    async def run(
        self,
        user_query: str,
        session_id: str | None = None,
    ) -> BusinessAgentResponse:
        _ = session_id or f"biz-{uuid.uuid4().hex[:8]}"
        trace_id = str(uuid.uuid4())
        steps: list[dict[str, Any]] = []

        # 1) 业务侧匹配意图
        intent = self.match_intent(user_query)
        allowed = list(intent.allowed_tools)
        system_prompt = self._build_system_prompt(intent)

        # 2) ReAct 循环
        history: list[str] = []
        final_answer: str = ""
        success: bool = False
        error: str | None = None
        tools_used: list[str] = []

        for step_idx in range(self._max_steps):
            history_block = "\n".join(history) if history else "（尚无）"
            user_prompt = self._build_react_user_prompt(user_query, history_block)

            try:
                resp = await self._router.chat(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    model_preference=None,
                    temperature=0.2,
                )
            except Exception as e:  # noqa: BLE001
                err = f"LLM 调用失败: {e}"
                logger.exception(err)
                error = err
                steps.append({"step": step_idx, "phase": "llm", "error": err})
                break

            raw = getattr(resp, "content", "") or ""
            steps.append({"step": step_idx, "phase": "react", "raw_llm": raw[:4000]})

            thought, action, action_input, final = parse_react_step(raw)
            if final:
                final_answer = final
                success = True
                break

            if not action:
                error = "模型未给出 Action 或 Final Answer"
                steps.append({"step": step_idx, "phase": "parse", "error": error})
                break

            if action not in allowed:
                obs = f"错误: 工具 [{action}] 不在当前意图允许列表中。"
            else:
                obs = await self._invoke_tool(action, action_input or {})
                if action not in tools_used:
                    tools_used.append(action)

            history.append(
                f"Step {step_idx + 1}\nThought: {thought or ''}\n"
                f"Action: {action}\nAction Input: {action_input or {}}\n"
                f"Observation: {obs}\n"
            )
            steps.append(
                {
                    "step": step_idx,
                    "phase": "tool",
                    "action": action,
                    "action_input": action_input,
                    "observation": obs[:8000],
                }
            )

        if not success and not error and not final_answer:
            error = f"已达到最大步数 ({self._max_steps})，未得到 Final Answer。"

        # 3) 引擎侧评估
        evaluation = self._evaluator.evaluate(
            _EvalStub(
                success=success,
                final_answer=final_answer,
                steps=steps,
                error=error,
            )
        )

        # 4) hard_failed 兜底
        if evaluation.hard_failed and not final_answer:
            final_answer = self.fallback_answer
            success = True
            evaluation = self._evaluator.evaluate(
                _EvalStub(
                    success=True,
                    final_answer=final_answer,
                    steps=steps,
                    error=None,
                )
            )

        return BusinessAgentResponse(
            answer=final_answer,
            intent=intent.name,
            success=success,
            trace_id=trace_id,
            tools_used=tools_used,
            evaluation=evaluation,
            steps=steps,
            error=error,
        )

    # ── 私有辅助 ──
    def _build_system_prompt(self, intent: BusinessIntent) -> str:
        """拼装系统 prompt：人设 + 工具说明 + 业务提示。"""
        tool_desc_lines = []
        for t in self._registry.get_all_tools():
            if t.name in intent.allowed_tools:
                tool_desc_lines.append(f"- {t.name}: {t.description}")
        tool_desc = "\n".join(tool_desc_lines) or "（无可用工具）"
        return (
            self.system_prompt
            + f"\n\n## 当前业务意图\n{intent.name}\n\n"
            f"## 工具说明\n{tool_desc}\n\n"
            f"## 业务提示\n{intent.system_extra}"
        )

    @staticmethod
    def _build_react_user_prompt(query: str, history_block: str) -> str:
        return f"""## 用户问题
{query}

## 已执行的步骤与观察
{history_block}

请输出下一步：要么 Action + Action Input，要么 Final Answer。"""

    async def _invoke_tool(self, name: str, args: dict[str, Any]) -> str:
        try:
            tool = self._registry.get_tool(name)
        except KeyError as e:
            return f"工具 [{name}] 未注册: {e}"
        try:
            return str(await tool.execute(**args))
        except Exception as e:  # noqa: BLE001
            return f"工具 [{name}] 执行失败: {e}"


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------
@dataclass
class _EvalStub:
    """给 Evaluator 的最小输入（避免依赖完整 AgentResponse）。"""

    success: bool
    final_answer: str
    steps: list[Any]
    error: str | None
    degraded: bool = False


# ---------------------------------------------------------------------------
# Mock ModelRouter（演示 / 单测用）
# ---------------------------------------------------------------------------
@dataclass
class _MockLLMResponse:
    content: str


class MockModelRouter:
    """按预置脚本返回 ReAct 文本；脚本用完时根据用户消息兜底。"""

    def __init__(self, scripted: list[str] | None = None) -> None:
        self._responses = list(scripted or [])
        self._idx = 0

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model_preference: str | None = None,
        **kwargs: Any,
    ) -> _MockLLMResponse:
        if self._idx < len(self._responses):
            content = self._responses[self._idx]
            self._idx += 1
            return _MockLLMResponse(content)
        last_user = next(
            (m["content"] for m in reversed(messages) if m["role"] == "user"), ""
        )
        if re.search(r"\d{4,}", last_user):
            return _MockLLMResponse(
                "Thought: 看起来需要查一下具体数据。\n"
                "Final Answer: 已根据您提供的信息查询到相关结果。"
            )
        return _MockLLMResponse(
            "Thought: 简单答复。\n"
            "Final Answer: 您好，请问有什么可以帮您？"
        )


def build_mock_agent(agent_cls: type[BaseBusinessAgent], scripted: list[str] | None = None):
    """工厂：用 mock 路由器 + 指定业务 Agent 类构造实例。"""
    return agent_cls(model_router=MockModelRouter(scripted=scripted))  # type: ignore[arg-type]
