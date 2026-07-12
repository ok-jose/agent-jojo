"""Stage 2 smoke test：完整验证 trace 持久化 + 查询。

链路：
1. 起一个 Tracer + 模拟 chat 调用（生成结构化 span）
2. 起一个 TraceStore（SQLite 替代 PG，本地验证逻辑）
3. 把 Tracer 里的 dirty trace 写到 SQLite
4. 用 store.list_traces / get_trace / get_stats 验证数据能查出来

为什么不直接用 PG：开发机 Docker 没起；用 SQLite 验证逻辑，PG 上等价。
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.infrastructure.database.models import Base
from app.infrastructure.llm.cost_calculator import calc_cost
from app.infrastructure.trace.store import TraceStore
from app.infrastructure.trace.tracer import Tracer


class FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = type("Msg", (), {"content": content})()


class FakeUsage:
    def __init__(self, p: int, c: int) -> None:
        self.prompt_tokens = p
        self.completion_tokens = c
        self.total_tokens = p + c


class FakeResp:
    def __init__(self, content: str, p: int, c: int, model: str) -> None:
        self.choices = [FakeChoice(content)]
        self.usage = FakeUsage(p, c)
        self.model = model


async def main() -> None:
    # 1. 起 SQLite + 建表（用 StaticPool 强制单 connection，避免 :memory: 多 DB 问题）
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    store = TraceStore(session_factory)
    tracer = Tracer()

    # 2. 模拟 3 次 chat 调用，产生不同状态的 trace
    print("\n=== 模拟 3 次 chat 调用 ===\n")

    # Trace 1：成功
    trace_id_1 = "trace-success-001"
    _simulate_chat(
        tracer,
        trace_id_1,
        model="deepseek-chat",
        prompt_tokens=120,
        completion_tokens=45,
        success=True,
    )

    # Trace 2：降级后成功
    trace_id_2 = "trace-degraded-002"
    _simulate_chat_with_fallback(
        tracer, trace_id_2, fallback_to="qwen-plus", prompt_tokens=80, completion_tokens=30
    )

    # Trace 3：失败
    trace_id_3 = "trace-failed-003"
    _simulate_chat_failure(tracer, trace_id_3, model="deepseek-chat", error_msg="all models failed")

    # 3. flush 到 DB
    print("\n=== Flush dirty traces ===\n")
    dirty = tracer.snapshot_dirty()
    print(f"dirty traces: {len(dirty)}")
    for trace in dirty:
        ok = await store.save_trace(trace)
        print(f"  saved trace_id={trace.trace_id} ok={ok}")

    # 4. 查 list_traces
    print("\n=== list_traces ===\n")
    summaries = await store.list_traces(limit=10)
    for s in summaries:
        print(
            f"  {s['trace_id']}: status={s['status']:<8} "
            f"cost=${s['total_cost_usd']:.8f} tokens={s['total_tokens']:>3} "
            f"latency={s['total_latency_ms']}ms"
        )

    assert len(summaries) == 3, f"应有 3 条，实际 {len(summaries)}"

    # 5. 查单个 trace
    print("\n=== get_trace(trace-degraded-002) ===\n")
    detail = await store.get_trace(trace_id_2)
    assert detail is not None
    print(f"  status: {detail['status']}")
    print(f"  total_cost_usd: {detail['total_cost_usd']}")
    print(f"  total_tokens: {detail['total_tokens']}")
    print(f"  spans: {len(detail['spans'])}")
    for span in detail["spans"]:
        print(f"    - {span['operation']} (attrs={list(span['attributes'].keys())[:5]}...)")
        print(f"        events: {[e['name'] for e in span['events']]}")

    assert detail["status"] == "degraded", f"应为 degraded，实际 {detail['status']}"
    assert detail["total_tokens"] == 110, "应有 110 tokens"
    assert len(detail["spans"]) == 3, "应有 3 个 span（chat + router + llm.call）"

    # 6. 查 stats
    print("\n=== get_stats ===\n")
    stats = await store.get_stats()
    print(f"  total_traces: {stats['total_traces']}")
    print(f"  status_breakdown: {stats['status_breakdown']}")
    print(f"  success_rate: {stats['success_rate']:.2%}")
    print(f"  total_cost_usd: {stats['total_cost_usd']:.8f}")
    print(f"  avg_cost_usd: {stats['avg_cost_usd']:.8f}")
    print(f"  model_usage: {stats['model_usage']}")
    print(f"  failure_breakdown: {stats['failure_breakdown']}")

    assert stats["total_traces"] == 3
    assert stats["status_breakdown"]["success"] == 1
    assert stats["status_breakdown"]["degraded"] == 1
    assert stats["status_breakdown"]["failed"] == 1
    assert "deepseek-chat" in stats["model_usage"]
    assert "qwen-plus" in stats["model_usage"]

    # 7. 测试 upsert：再 flush 一次，验证不报错 + 数据更新
    print("\n=== Upsert 测试：再 flush 同一个 trace ===\n")
    _simulate_chat(
        tracer,
        trace_id_1,
        model="deepseek-chat",
        prompt_tokens=200,
        completion_tokens=80,
        success=True,
    )
    dirty = tracer.snapshot_dirty()
    print(f"重新 flush {len(dirty)} 个 trace")
    for trace in dirty:
        ok = await store.save_trace(trace)
        assert ok

    detail_again = await store.get_trace(trace_id_1)
    print(f"  trace_id_1 total_tokens 更新为: {detail_again['total_tokens']}")
    assert detail_again["total_tokens"] == 280, "upsert 后 tokens 应更新为 280"

    print("\n🎉 Stage 2 smoke test 全部通过！")


def _simulate_chat(
    tracer: Tracer,
    trace_id: str,
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    success: bool,
) -> None:
    """模拟一次 chat 调用：trace + router + llm.call + end。"""
    t0 = time.perf_counter()
    span = tracer.start_trace(trace_id, "chat", attributes={"mode": "fallback_llm"})
    router_span = tracer.start_child_span(trace_id, "model_router.chat")
    tracer.add_event(
        router_span,
        "model_attempt",
        {
            "model_id": model,
            "priority": 0,
            "weight": 1.0,
            "breaker_state": "closed",
            "fallback_index": 0,
        },
    )
    cost = calc_cost(model, prompt_tokens, completion_tokens)
    tracer.set_attributes(
        router_span,
        {
            "candidates": [model],
            "selected_model": model,
            "success": success,
            "fallbacks": 0,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost_usd": round(cost, 8),
        },
    )
    tracer.end_span(router_span)

    llm_span = tracer.start_child_span(trace_id, "llm.call", parent_span_id=router_span.span_id)
    tracer.set_attributes(
        llm_span,
        {
            "model_id": model,
            "messages_count": 1,
            "latency_ms": 100.0,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost_usd": round(cost, 8),
            "success": success,
        },
    )
    tracer.end_span(llm_span)
    tracer.set_attributes(span, {"latency_ms": int((time.perf_counter() - t0) * 1000) + 100})
    tracer.end_span(span)


def _simulate_chat_with_fallback(
    tracer: Tracer, trace_id: str, *, fallback_to: str, prompt_tokens: int, completion_tokens: int
) -> None:
    """模拟降级：第一个失败 → 第二个成功。"""
    t0 = time.perf_counter()
    span = tracer.start_trace(trace_id, "chat", attributes={"mode": "fallback_llm"})
    router_span = tracer.start_child_span(trace_id, "model_router.chat")
    tracer.add_event(
        router_span,
        "model_attempt",
        {
            "model_id": "deepseek-chat",
            "priority": 0,
            "weight": 1.0,
            "breaker_state": "closed",
            "fallback_index": 0,
        },
    )
    tracer.add_event(
        router_span,
        "model_skipped",
        {
            "model_id": "deepseek-chat",
            "reason": "timeout",
            "error": "mock timeout",
        },
    )
    tracer.add_event(
        router_span,
        "model_attempt",
        {
            "model_id": fallback_to,
            "priority": 1,
            "weight": 1.0,
            "breaker_state": "closed",
            "fallback_index": 1,
        },
    )
    cost = calc_cost(fallback_to, prompt_tokens, completion_tokens)
    tracer.set_attributes(
        router_span,
        {
            "candidates": ["deepseek-chat", fallback_to],
            "selected_model": fallback_to,
            "success": True,
            "fallbacks": 1,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost_usd": round(cost, 8),
        },
    )
    tracer.end_span(router_span)

    # 第二个候选的 llm.call span（用于 model_usage 聚合）
    llm_span = tracer.start_child_span(trace_id, "llm.call", parent_span_id=router_span.span_id)
    tracer.set_attributes(
        llm_span,
        {
            "model_id": fallback_to,
            "messages_count": 1,
            "latency_ms": 100.0,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost_usd": round(cost, 8),
            "success": True,
        },
    )
    tracer.end_span(llm_span)

    tracer.set_attributes(span, {"latency_ms": int((time.perf_counter() - t0) * 1000) + 200})
    tracer.end_span(span)


def _simulate_chat_failure(tracer: Tracer, trace_id: str, *, model: str, error_msg: str) -> None:
    """模拟所有候选都失败。"""
    span = tracer.start_trace(trace_id, "chat", attributes={"mode": "fallback_llm"})
    router_span = tracer.start_child_span(trace_id, "model_router.chat")
    tracer.add_event(
        router_span,
        "model_attempt",
        {
            "model_id": model,
            "priority": 0,
            "weight": 1.0,
            "breaker_state": "open",
            "fallback_index": 0,
        },
    )
    tracer.add_event(
        router_span,
        "model_skipped",
        {
            "model_id": model,
            "reason": "circuit_open",
            "error": error_msg,
        },
    )
    tracer.set_attributes(
        router_span,
        {
            "candidates": [model],
            "success": False,
            "fallbacks": 1,
            "error": error_msg,
        },
    )
    tracer.end_span(router_span, error=error_msg)
    tracer.set_attributes(span, {"latency_ms": 50})
    tracer.end_span(span, error=error_msg)


if __name__ == "__main__":
    asyncio.run(main())
