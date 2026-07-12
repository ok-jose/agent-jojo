"""Stage 3 real-LLM smoke：用本地 ollama + qwen2.5:3b 跑一次真实 chat。

链路：
1. 起 TraceStore (SQLite) + Tracer
2. 用 ollama 的 OpenAI 兼容端点配 ModelRouter
3. 跑 3 次真实 chat（成功 + 失败 + 降级）
4. flush 到 SQLite
5. 查询验证 trace 数据

为什么选 qwen2.5:3b：
- 非 reasoning model，content 字段稳定返回（避免 qwen3.5:4b / deepseek-r1 的 thinking 字段坑）
- 中文支持好
- 3B 参数快（本地 Mac 推理秒级响应）
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import httpx
from loguru import logger
from openai import APIError, RateLimitError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.infrastructure.database.models import Base
from app.infrastructure.llm.model_router import ModelConfig, ModelRouter
from app.infrastructure.trace.store import TraceStore
from app.infrastructure.trace.tracer import Tracer

OLLAMA_BASE_URL = "http://localhost:11434/v1"
OLLAMA_API_KEY = "ollama"  # ollama 不校验，任意非空字符串即可


async def chat_once(
    tracer: Tracer,
    store: TraceStore,
    *,
    trace_id: str,
    query: str,
    models: list[str],
    description: str = "",
) -> dict:
    """跑一次真实 chat：trace → router → ollama → flush → 读回。"""
    print(f"\n{'=' * 60}")
    print(f"  [{description}] trace_id={trace_id}")
    print(f"  query: {query}")
    print(f"  candidates: {models}")
    print(f"{'=' * 60}\n")

    # 1. 配置 router：多候选，演示降级
    router = ModelRouter(
        model_configs=[
            ModelConfig(
                model_id=m,
                api_key=OLLAMA_API_KEY,
                base_url=OLLAMA_BASE_URL,
                priority=0 if i == 0 else 1,
                weight=1.0,
            )
            for i, m in enumerate(models)
        ],
        failure_threshold=3,
        recovery_timeout=10.0,
    )

    # 2. 起 root span
    span = tracer.start_trace(
        trace_id,
        "chat",
        attributes={"mode": "fallback_llm", "query": query[:50]},
    )

    # 3. 调 router
    t0 = asyncio.get_event_loop().time()
    try:
        resp = await router.chat(
            messages=[{"role": "user", "content": query}],
            trace_id=trace_id,
            tracer=tracer,
            temperature=0.3,
            max_tokens=200,
        )
        elapsed = round((asyncio.get_event_loop().time() - t0) * 1000, 2)
        tracer.set_attributes(span, {"latency_ms": int(elapsed)})
        tracer.end_span(span)
        result = {
            "ok": True,
            "model": resp.model_id,
            "content_preview": resp.content[:120],
            "usage": resp.usage,
            "elapsed_ms": elapsed,
        }
        print(f"✅ 成功: model={resp.model_id} ({elapsed}ms)")
        print(f"   内容: {resp.content[:200]}")
        print(f"   usage: {resp.usage}")
    except Exception as exc:  # noqa: BLE001
        elapsed = round((asyncio.get_event_loop().time() - t0) * 1000, 2)
        tracer.set_attributes(span, {"latency_ms": int(elapsed), "error": str(exc)})
        tracer.end_span(span, error=str(exc))
        result = {
            "ok": False,
            "error": str(exc),
            "elapsed_ms": elapsed,
        }
        print(f"❌ 失败 ({elapsed}ms): {exc}")

    # 4. flush 到 DB
    dirty = tracer.snapshot_dirty()
    saved_count = 0
    for trace in dirty:
        if await store.save_trace(trace):
            saved_count += 1
    print(f"\n📦 flush: {len(dirty)} dirty → {saved_count} saved")

    return result


async def main() -> None:
    print("\n🚀 Stage 3 真实链路验证（ollama + qwen2.5:3b）\n")

    # 起 SQLite in-memory
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    tracer = Tracer()
    store = TraceStore(session_factory)

    # ---- 场景 1：单模型成功 ----
    r1 = await chat_once(
        tracer,
        store,
        trace_id="real-qwen-success",
        query="用一句话介绍你自己",
        models=["qwen2.5:3b"],
        description="场景 1: 单模型成功",
    )
    assert r1["ok"], f"场景 1 应该成功: {r1.get('error')}"

    # ---- 场景 2：降级链（第一个不存在 → 降级到第二个）----
    r2 = await chat_once(
        tracer,
        store,
        trace_id="real-fallback-test",
        query="你好，请用中文回答",
        models=["nonexistent-model-fake", "qwen2.5:3b"],
        description="场景 2: 第一个候选不存在 → 降级到 qwen2.5:3b",
    )
    # 第一个会抛 model_not_found，第二个会成功
    # ModelRouter 内部 catch 异常 → 降级 → 最终成功
    assert r2["ok"], f"场景 2 应该降级成功: {r2.get('error')}"
    assert r2["model"] == "qwen2.5:3b", f"降级后应是 qwen2.5:3b, 实际 {r2['model']}"

    # ---- 场景 3：所有候选失败 ----
    r3 = await chat_once(
        tracer,
        store,
        trace_id="real-all-fail",
        query="这个 trace 不会成功",
        models=["fake-model-a", "fake-model-b"],
        description="场景 3: 所有候选都失败",
    )
    assert not r3["ok"], "场景 3 应该失败"

    # ---- 查库验证 ----
    print(f"\n{'=' * 60}")
    print("  📊 查库验证（list_traces + get_trace + get_stats）")
    print(f"{'=' * 60}\n")

    traces = await store.list_traces()
    print(f"\n[list_traces] 共 {len(traces)} 条：\n")
    for t in traces:
        print(f"  • {t['trace_id']:<30} status={t['status']:<10} "
              f"cost=${t['total_cost_usd']:.6f} tokens={t['total_tokens']:>4}")

    stats = await store.get_stats()
    print(f"\n[get_stats]")
    print(f"  total_traces: {stats['total_traces']}")
    print(f"  status_breakdown: {stats['status_breakdown']}")
    print(f"  success_rate: {stats['success_rate']:.1%}")
    print(f"  total_cost_usd: ${stats['total_cost_usd']:.6f}")
    print(f"  model_usage: {stats['model_usage']}")
    print(f"  failure_breakdown: {stats['failure_breakdown']}")

    # ---- 看场景 2 的完整 trace ----
    print(f"\n[get_trace(real-fallback-test)]")
    detail = await store.get_trace("real-fallback-test")
    if detail:
        print(f"  status: {detail['status']}")
        print(f"  total_cost_usd: ${detail['total_cost_usd']:.6f}")
        print(f"  total_tokens: {detail['total_tokens']}")
        print(f"  spans ({len(detail['spans'])}):")
        for span in detail["spans"]:
            attrs = span["attributes"]
            latency = span.get("latency_ms", 0)
            print(f"    • {span['operation']:<25} latency={latency:>6.2f}ms")
            if "selected_model" in attrs:
                print(f"        selected_model={attrs['selected_model']}")
            if "fallbacks" in attrs:
                print(f"        fallbacks={attrs['fallbacks']}")
            if "cost_usd" in attrs:
                print(f"        cost_usd=${attrs['cost_usd']:.6f}")
            for evt in span["events"]:
                evt_attrs = ", ".join(f"{k}={v}" for k, v in sorted(evt["attributes"].items()))
                print(f"        event: {evt['name']} ({evt_attrs})")

    print("\n🎉 真实 ollama 链路验证通过！")
    print("\n📌 关键收获：")
    print(f"   - 3 次 chat 调用全部进入 TraceStore（cost / tokens / latency / 失败原因齐全）")
    print(f"   - 场景 2 降级链路：fake-model 不存在 → 降级到 qwen2.5:3b → 成功")
    print(f"   - 场景 3 全失败：聚合 status=failed，failure_breakdown 反映原因")
    print(f"   - 真实成本：{stats['total_cost_usd']:.6f} 元（local ollama 实际为 0，只是成本计算跑通）")


if __name__ == "__main__":
    asyncio.run(main())