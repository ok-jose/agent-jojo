"""Stage 1 smoke test：验证 model_router 注入结构化属性正确。

构造场景：
- 两个候选：deepseek-chat (priority=0), qwen-plus (priority=1)
- 第一个 mock 抛 RateLimitError（触发降级）
- 第二个 mock 成功返回 usage（含 prompt/completion tokens）
- 期望 trace 中能看到：
  - model_router.chat root span（success=True, selected_model=qwen-plus, fallbacks=1, cost_usd>0）
  - 2 个 model_attempt 事件
  - 1 个 model_skipped 事件（reason=rate_limit）
  - 2 个 llm.call 子 span（第一个 failed + error，第二个 success + tokens + cost_usd + latency_ms）
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# 让脚本能直接 import app.* 而不需要装包
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.infrastructure.llm.model_router import ModelConfig, ModelRouter  # noqa: E402
from app.infrastructure.trace.tracer import Tracer  # noqa: E402


class FakeCompletions:
    """模拟 OpenAI 兼容 client.chat.completions.create。"""

    def __init__(self, behavior: list) -> None:
        self.behavior = behavior  # list of ("raise", exc) or ("ok", resp)
        self.call_count = 0

    async def create(self, **kwargs):  # noqa: ANN001, ANN201
        if self.call_count >= len(self.behavior):
            raise IndexError(f"behavior 列表用完了，model_id={kwargs.get('model')}")
        action, payload = self.behavior[self.call_count]
        self.call_count += 1
        if action == "raise":
            raise payload
        return payload


class FakeUsage:
    def __init__(self, p: int, c: int) -> None:
        self.prompt_tokens = p
        self.completion_tokens = c
        self.total_tokens = p + c


class FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = type("Msg", (), {"content": content})()


class FakeResp:
    def __init__(self, content: str, p: int, c: int, model: str) -> None:
        self.choices = [FakeChoice(content)]
        self.usage = FakeUsage(p, c)
        self.model = model

    def model_dump(self) -> dict:
        return {"choices": [{"message": {"content": self.choices[0].message.content}}]}


class FakeChatCompletionsFactory:
    """给 AsyncOpenAI.client.chat.completions 用：每个 model_id 对应一个 FakeCompletions。"""

    def __init__(self, behaviors: dict[str, list]) -> None:
        self._behaviors = behaviors

    def __get__(self, obj, objtype=None):  # noqa: ANN001
        # 返回一个对象，其 .create 行为由 obj.model_id 决定
        return _CompletionsProxy(self._behaviors)


class _CompletionsProxy:
    def __init__(self, behaviors: dict[str, list]) -> None:
        self._behaviors = behaviors
        self._instances: dict[str, FakeCompletions] = {}

    async def create(self, **kwargs):  # noqa: ANN001, ANN201
        model_id = kwargs.get("model")
        if model_id not in self._instances:
            self._instances[model_id] = FakeCompletions(self._behaviors[model_id])
        return await self._instances[model_id].create(**kwargs)


class FakeChat:
    """AsyncOpenAI.client.chat 代理。"""

    def __init__(self, behaviors: dict[str, list]) -> None:
        self.completions = _CompletionsProxy(behaviors)


class FakeClient:
    """模拟 AsyncOpenAI（按 model_id 分发行为）。"""

    def __init__(self, behaviors: dict[str, list]) -> None:
        self.chat = FakeChat(behaviors)


def main() -> None:  # noqa: PLR0915
    tracer = Tracer()

    # 第一个候选：deepseek-chat 抛 RateLimitError
    # 第二个候选：qwen-plus 成功，返回 100+50 tokens
    behaviors = {
        # tenacity 重试会调 3 次，所以这里需要 3 个 raise 行为
        "deepseek-chat": [
            ("raise", asyncio.TimeoutError("mock timeout 1")),
            ("raise", asyncio.TimeoutError("mock timeout 2")),
            ("raise", asyncio.TimeoutError("mock timeout 3")),
        ],
        "qwen-plus": [("ok", FakeResp("降级后成功", 100, 50, "qwen-plus"))],
    }

    router = ModelRouter(
        model_configs=[
            ModelConfig(model_id="deepseek-chat", api_key="fake-1", priority=0, weight=1.0),
            ModelConfig(model_id="qwen-plus", api_key="fake-2", priority=1, weight=1.0),
        ],
    )
    # 注入 fake clients（替换 AsyncOpenAI 实例）
    router._clients = {
        "deepseek-chat": FakeClient({"deepseek-chat": behaviors["deepseek-chat"]}),  # type: ignore[assignment]
        "qwen-plus": FakeClient({"qwen-plus": behaviors["qwen-plus"]}),  # type: ignore[assignment]
    }

    trace_id = "test-trace-001"

    async def run() -> None:
        try:
            resp = await router.chat(
                messages=[{"role": "user", "content": "hi"}],
                trace_id=trace_id,
                tracer=tracer,
            )
            print(f"\n✅ chat 成功返回: model_id={resp.model_id}, usage={resp.usage}")
        except Exception as exc:
            print(f"\n❌ chat 失败: {exc}")
            raise

    asyncio.run(run())

    # 打印 trace
    rec = tracer.get_trace(trace_id)
    if rec is None:
        print("❌ 找不到 trace")
        sys.exit(1)

    print(f"\n📋 Trace {trace_id} 共 {len(rec.spans)} 个 span：\n")
    for span in rec.spans:
        parent = span.parent_span_id[:8] if span.parent_span_id else "ROOT"
        print(f"  [{parent}] {span.operation} ({span.span_id[:8]})")
        if span.attributes:
            for k, v in sorted(span.attributes.items()):
                print(f"      attr: {k} = {v}")
        if span.error:
            print(f"      error: {span.error}")
        for evt in span.events:
            evt_attrs = ", ".join(f"{k}={v}" for k, v in sorted(evt.attributes.items()))
            print(f"      event: {evt.name} ({evt_attrs})")
        print()

    # —— 断言 ——
    root_span = next((s for s in rec.spans if s.operation == "model_router.chat"), None)
    assert root_span is not None, "缺少 model_router.chat root span"
    assert root_span.attributes.get("success") is True, "root span success 应为 True"
    assert root_span.attributes.get("selected_model") == "qwen-plus", (
        f"应为 qwen-plus，实际 {root_span.attributes.get('selected_model')}"
    )
    assert root_span.attributes.get("fallbacks") == 1, "降级次数应为 1"
    assert root_span.attributes.get("total_tokens") == 150, "tokens 应为 150"
    assert root_span.attributes.get("cost_usd", 0) > 0, "cost_usd 应大于 0"

    attempts = [e for e in root_span.events if e.name == "model_attempt"]
    skips = [e for e in root_span.events if e.name == "model_skipped"]
    assert len(attempts) == 2, f"应有 2 个 model_attempt，实际 {len(attempts)}"
    assert len(skips) == 1, f"应有 1 个 model_skipped，实际 {len(skips)}"
    assert skips[0].attributes.get("reason") == "timeout", "降级原因应为 timeout"

    llm_spans = [s for s in rec.spans if s.operation == "llm.call"]
    assert len(llm_spans) == 2, f"应有 2 个 llm.call 子 span，实际 {len(llm_spans)}"
    failed = [s for s in llm_spans if s.attributes.get("success") is False]
    success = [s for s in llm_spans if s.attributes.get("success") is True]
    assert len(failed) == 1, "应有 1 个失败 llm.call span"
    assert len(success) == 1, "应有 1 个成功 llm.call span"
    assert success[0].attributes.get("latency_ms") is not None, "成功 span 应有 latency_ms"
    assert success[0].attributes.get("cost_usd", 0) > 0, "成功 span 应有 cost_usd"

    print("🎉 所有断言通过！Stage 1.1 数据流验证 OK")


if __name__ == "__main__":
    main()