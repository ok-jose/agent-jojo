"""ModelRouter 单元测试：路由 / 降级 / 限流 / 熔断器 / 重试。

覆盖：
- 空配置拒绝
- configs 按 priority 排序
- 候选选择：model_preference 精确匹配 vs 回退到全部
- 同优先级内按 weight 加权随机（用 mock random 验证顺序）
- 熔断器 OPEN 时跳过该模型
- 多模型降级链路
- tenacity 重试：RateLimitError / APIError / asyncio.TimeoutError

实现要点：
- 替换 _try_model 的 stub 必须返回 LLMResponse（_try_model 实际返回类型）
- 替换 client.chat.completions.create 的 fake_create 返回 SimpleNamespace
  （openai ChatCompletion 的轻量替身）
- 用 monkeypatch 把 asyncio.sleep 替换为 0 等待，避免指数退避拖慢测试
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import APIError, RateLimitError

from app.infrastructure.llm import ModelConfig, ModelRouter
from app.infrastructure.llm.circuit_breaker import CircuitState
from app.infrastructure.llm.model_router import LLMResponse

# ---------- 测试夹具 ----------


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch):
    """把 asyncio.sleep 替换为 0 等待，加速 tenacity 指数退避。

    直接用普通函数实现，避开 AsyncMock 在某些路径下产生"coroutine was never awaited"警告。
    """

    async def _zero_sleep(*args, **kwargs):
        # 立即返回 0 等待，但仍走 asyncio 原生类型以保持兼容性
        return None

    monkeypatch.setattr(asyncio, "sleep", _zero_sleep)
    return _zero_sleep


def _fake_resp(content: str = "hi", prompt_tokens: int = 1, completion_tokens: int = 1):
    """构造一个长得像 openai ChatCompletion 的对象（用于 fake_create 替换 client.create）。"""
    return SimpleNamespace(
        id="chatcmpl-fake",
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def _make_router(*configs: ModelConfig) -> ModelRouter:
    """便利构造：用 fake api_key 构造 router，不触网。"""
    return ModelRouter(list(configs))


def _llm_resp(content: str, model_id: str = "m1") -> LLMResponse:
    """构造一个真实的 LLMResponse（_try_model 的返回类型），用于 stub。"""
    return LLMResponse(
        content=content,
        model_id=model_id,
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )


# ---------- 配置 / 候选选择 ----------


def test_empty_configs_raises() -> None:
    """空 model_configs 应在构造时抛 ValueError。"""
    with pytest.raises(ValueError):
        ModelRouter([])


def test_configs_sorted_by_priority() -> None:
    """configs 在 __init__ 中应按 priority 升序排序。"""
    router = _make_router(
        ModelConfig(model_id="b", api_key="k", priority=2),
        ModelConfig(model_id="a", api_key="k", priority=0),
        ModelConfig(model_id="c", api_key="k", priority=1),
    )
    assert [c.model_id for c in router._configs] == ["a", "c", "b"]


def test_select_candidates_preference_exact_match() -> None:
    """model_preference 精确命中时，候选列表只包含该模型。"""
    router = _make_router(
        ModelConfig(model_id="a", api_key="k", priority=0),
        ModelConfig(model_id="b", api_key="k", priority=1),
    )
    cands = router._select_candidates("b")
    assert [c.model_id for c in cands] == ["b"]


def test_select_candidates_preference_miss_falls_back_to_all() -> None:
    """model_preference 找不到时，回退到全部候选（按 priority 排序）。"""
    router = _make_router(
        ModelConfig(model_id="a", api_key="k", priority=1),
        ModelConfig(model_id="b", api_key="k", priority=0),
    )
    cands = router._select_candidates("nonexistent")
    assert [c.model_id for c in cands] == ["b", "a"]


def test_weighted_random_higher_weight_ranked_first_under_deterministic_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当 random.random() 固定返回 0.5 时，weight 越大分越高 → 排越前。

    数学：score = random.random() ** (1/weight)
    - weight=2.0 → 0.5^0.5 = 0.707
    - weight=1.0 → 0.5^1.0 = 0.500
    - weight=0.5 → 0.5^2.0 = 0.250
    期望顺序：weight 2.0, 1.0, 0.5。
    """
    import app.infrastructure.llm.model_router as mr

    monkeypatch.setattr(mr.random, "random", lambda: 0.5)

    router = _make_router(
        ModelConfig(model_id="low", api_key="k", weight=0.5, priority=0),
        ModelConfig(model_id="mid", api_key="k", weight=1.0, priority=0),
        ModelConfig(model_id="high", api_key="k", weight=2.0, priority=0),
    )
    cands = router._select_candidates(None)
    assert [c.model_id for c in cands] == ["high", "mid", "low"]


def test_weighted_random_distribution_higher_weight_selected_more_often() -> None:
    """统计意义上，weight 越大的模型在随机排序中越靠前。

    跑 2000 次 trial，weight=2.0 vs weight=1.0 时，2.0 排第一的概率应远高于 0.5。
    理论值：P(score_2 > score_1) = P(sqrt(u1) > u2) = ∫₀¹ (1-x²) dx = 2/3 ≈ 0.667。
    阈值 0.60 留 1.5σ 余量。
    """
    router = _make_router(
        ModelConfig(model_id="w1", api_key="k", weight=1.0, priority=0),
        ModelConfig(model_id="w2", api_key="k", weight=2.0, priority=0),
    )
    first_count = {"w1": 0, "w2": 0}
    for _ in range(2000):
        cands = router._select_candidates(None)
        first_count[cands[0].model_id] += 1
    # w2 应显著领先
    assert first_count["w2"] > first_count["w1"], first_count
    # w2 的占比应明显高于 50%
    assert first_count["w2"] / 2000 > 0.60


# ---------- 多模型降级链路 ----------


async def test_open_circuit_breaker_skips_model(fast_sleep) -> None:
    """当第一个模型的熔断器处于 OPEN 时，应被跳过，直接走第二个。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
    )
    # 把 m1 的熔断器强制设为 OPEN（在恢复窗口内）
    router._breakers["m1"]._state = CircuitState.OPEN
    router._breakers["m1"]._last_failure_time = time.monotonic()

    # m1 不应被调用；m2 用 stub 替 _try_model 返回成功
    m1_try_called = False
    m2_try_called = False

    async def stub(model_id: str, messages, **kwargs):
        nonlocal m1_try_called, m2_try_called
        if model_id == "m1":
            m1_try_called = True
            raise AssertionError("m1 不应被调用")
        m2_try_called = True
        return _llm_resp(content="from m2", model_id=model_id)

    router._try_model = stub  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])

    assert m1_try_called is False
    assert m2_try_called is True
    assert resp.content == "from m2"
    assert resp.model_id == "m2"


async def test_first_model_fails_falls_through_to_second() -> None:
    """第一个模型 APIError 时，应自动降级到第二个模型。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
    )

    async def stub(model_id, messages, **kwargs):
        if model_id == "m1":
            req = httpx.Request("POST", "https://x/v1/chat/completions")
            raise APIError("boom", request=req, body=None)
        return _llm_resp(content="from m2", model_id=model_id)

    router._try_model = stub  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert resp.content == "from m2"
    assert resp.model_id == "m2"


async def test_all_models_fail_raises_runtime_error() -> None:
    """所有候选模型都失败时，应抛 RuntimeError，并保留最后一个错误。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
    )

    async def stub(model_id, messages, **kwargs):
        raise APIError(f"{model_id} fail", request=httpx.Request("POST", "https://x/v1"), body=None)

    router._try_model = stub  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="所有候选模型均不可用"):
        await router.chat([{"role": "user", "content": "hi"}])


async def test_first_model_breaker_open_uses_third_when_second_also_open() -> None:
    """两个候选都 OPEN 时，仍能落到第三个可用候选。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
        ModelConfig(model_id="m3", api_key="k", base_url="https://x/v1", priority=2),
    )
    for mid in ("m1", "m2"):
        router._breakers[mid]._state = CircuitState.OPEN
        router._breakers[mid]._last_failure_time = time.monotonic()

    async def stub(model_id, messages, **kwargs):
        return _llm_resp(content=f"from {model_id}", model_id=model_id)

    router._try_model = stub  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert resp.model_id == "m3"


# ---------- tenacity 重试 ----------


async def test_tenacity_retries_rate_limit_error_then_succeeds(fast_sleep) -> None:
    """RateLimitError 应触发 tenacity 重试，第 3 次成功时应返回结果。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
    )
    req = httpx.Request("POST", "https://x/v1/chat/completions")
    call_count = {"n": 0}

    async def fake_create(**kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise RateLimitError(
                "rate",
                response=httpx.Response(429, request=req),
                body=None,
            )
        return _fake_resp(content="finally-ok")

    router._clients["m1"].chat.completions.create = fake_create  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert call_count["n"] == 3, f"应被重试 3 次（含 1 次成功），实际 {call_count['n']}"
    assert resp.content == "finally-ok"


async def test_tenacity_retries_api_error_then_succeeds(fast_sleep) -> None:
    """APIError（5xx 等）应触发 tenacity 重试。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
    )
    call_count = {"n": 0}

    async def fake_create(**kwargs):
        call_count["n"] += 1
        if call_count["n"] < 2:
            raise APIError(
                "5xx",
                request=httpx.Request("POST", "https://x/v1"),
                body=None,
            )
        return _fake_resp(content="ok-after-5xx")

    router._clients["m1"].chat.completions.create = fake_create  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert call_count["n"] == 2
    assert resp.content == "ok-after-5xx"


async def test_tenacity_retries_timeout_error_then_succeeds(fast_sleep) -> None:
    """asyncio.TimeoutError 应触发 tenacity 重试。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
    )
    call_count = {"n": 0}

    async def fake_create(**kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise TimeoutError()
        return _fake_resp(content="ok-after-timeout")

    router._clients["m1"].chat.completions.create = fake_create  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert call_count["n"] == 3
    assert resp.content == "ok-after-timeout"


async def test_tenacity_exhausts_retries_then_falls_through(fast_sleep) -> None:
    """连续 3 次都失败时，应放弃当前模型，降级到下一个。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
    )
    req = httpx.Request("POST", "https://x/v1")
    m1_calls = {"n": 0}

    async def fake_create_m1(**kwargs):
        m1_calls["n"] += 1
        raise RateLimitError("rate", response=httpx.Response(429, request=req), body=None)

    async def fake_create_m2(**kwargs):
        return _fake_resp(content="from m2")

    router._clients["m1"].chat.completions.create = fake_create_m1  # type: ignore[assignment]
    router._clients["m2"].chat.completions.create = fake_create_m2  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert m1_calls["n"] == 3, f"m1 应被尝试 3 次（含重试），实际 {m1_calls['n']}"
    assert resp.model_id == "m2"
    assert resp.content == "from m2"


async def test_non_retryable_error_falls_through_immediately(fast_sleep) -> None:
    """非可重试异常（如 ValueError）不应触发重试，应立即降级。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1),
    )
    m1_calls = {"n": 0}

    async def fake_create_m1(**kwargs):
        m1_calls["n"] += 1
        raise ValueError("bad request format")  # 非 (RateLimitError, APIError, TimeoutError)

    async def fake_create_m2(**kwargs):
        return _fake_resp(content="from m2")

    router._clients["m1"].chat.completions.create = fake_create_m1  # type: ignore[assignment]
    router._clients["m2"].chat.completions.create = fake_create_m2  # type: ignore[assignment]
    resp = await router.chat([{"role": "user", "content": "hi"}])
    assert m1_calls["n"] == 1, f"ValueError 不应被重试，但调用了 {m1_calls['n']} 次"
    assert resp.model_id == "m2"


# ---------- 成功路径 ----------


async def test_chat_returns_llm_response_with_usage(fast_sleep) -> None:
    """成功调用应返回带 usage / model_id / content 的 LLMResponse。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0),
    )

    async def fake_create(**kwargs):
        return _fake_resp(content="hello world", prompt_tokens=3, completion_tokens=2)

    router._clients["m1"].chat.completions.create = fake_create  # type: ignore[assignment]
    resp = await router.chat(
        [{"role": "user", "content": "hi"}],
        temperature=0.3,
        max_tokens=100,
    )
    assert resp.content == "hello world"
    assert resp.model_id == "m1"
    assert resp.usage == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    assert resp.raw is None  # fake resp 没有 model_dump


async def test_chat_passes_model_preference() -> None:
    """model_preference 应路由到指定模型（即使它优先级低）。"""
    router = _make_router(
        ModelConfig(model_id="a", api_key="k", base_url="https://x/v1", priority=0),
        ModelConfig(model_id="b", api_key="k", base_url="https://x/v1", priority=5),
    )

    async def stub(model_id, messages, **kwargs):
        return _llm_resp(content=f"from {model_id}", model_id=model_id)

    router._try_model = stub  # type: ignore[assignment]
    resp = await router.chat(
        [{"role": "user", "content": "hi"}],
        model_preference="b",
    )
    assert resp.model_id == "b"


# ---------- 熔断器集成：失败计数最终跳闸 ----------


async def test_repeated_failures_trip_breaker_and_skip_model(fast_sleep) -> None:
    """持续失败会让熔断器跳闸，下次调用应直接被跳过（不再调用 _try_model）。"""
    router = _make_router(
        ModelConfig(model_id="m1", api_key="k", base_url="https://x/v1", priority=0, weight=1.0),
        ModelConfig(model_id="m2", api_key="k", base_url="https://x/v1", priority=1, weight=1.0),
    )
    # 把 m1 的熔断器阈值改小，便于快速跳闸
    router._breakers["m1"].failure_threshold = 1
    # 保持默认 recovery_timeout (0.1s) 即可：本测试两轮 chat 间隔远小于 0.1s

    call_log: list[str] = []

    async def stub(model_id, messages, **kwargs):
        call_log.append(model_id)
        if model_id == "m1":
            raise APIError("boom", request=httpx.Request("POST", "https://x/v1"), body=None)
        return _llm_resp(content="from m2", model_id=model_id)

    router._try_model = stub  # type: ignore[assignment]

    # 第一次调用：m1 失败（计入 m1 熔断器），降级到 m2 成功
    resp1 = await router.chat([{"role": "user", "content": "hi"}])
    assert resp1.model_id == "m2"

    # 再次调用：m1 的熔断器已 OPEN（在恢复窗口内），直接跳过
    resp2 = await router.chat([{"role": "user", "content": "hi"}])
    assert resp2.model_id == "m2"

    # m1 在第二次 chat 中不应被调用
    m1_call_count = sum(1 for x in call_log if x == "m1")
    assert m1_call_count == 1, f"m1 第二次应被熔断跳过，实际被调用 {m1_call_count} 次"
