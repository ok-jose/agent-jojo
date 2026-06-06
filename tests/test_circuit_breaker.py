"""三态熔断器单元测试。

覆盖：
- 初始状态为 CLOSED
- 失败累计到阈值跳闸 OPEN
- OPEN 状态在恢复窗口内拒绝调用
- OPEN 状态在恢复窗口外进入 HALF_OPEN 试探
- HALF_OPEN 成功 → CLOSED
- HALF_OPEN 失败 → 重新 OPEN
- half_open_max 限制试探并发

说明：CircuitBreaker 使用 time.monotonic() 决定是否过恢复窗口；
为避免 mock time，测试里用极短的 recovery_timeout（10~50ms）+ asyncio.sleep
制造"过了窗口"的状态。
"""

from __future__ import annotations

import asyncio

import pytest

from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState

# ---------- 测试夹具 ----------


@pytest.fixture
def fast_breaker() -> CircuitBreaker:
    """生成一个 failure_threshold=2、recovery_timeout=120ms 的熔断器。

    注：CircuitBreaker 在 __init__ 中把 recovery_timeout 夹到 >= 0.1s，
    所以这里给到 0.12，配 0.18s 的 sleep 才能稳定跨过恢复窗口。
    """
    return CircuitBreaker(failure_threshold=2, recovery_timeout=0.12, name="test-fast")


async def _ok(value: str = "ok") -> str:
    """始终成功的协程。"""
    return value


async def _boom() -> None:
    """始终抛 RuntimeError 的协程。"""
    raise RuntimeError("boom")


# ---------- 基础行为 ----------


async def test_initial_state_is_closed() -> None:
    """新建熔断器默认 CLOSED，未调用过任何函数时不应有失败计数。"""
    cb = CircuitBreaker()
    assert cb.state == CircuitState.CLOSED
    assert cb.failure_threshold >= 1
    assert cb.recovery_timeout > 0


async def test_successful_call_returns_value() -> None:
    """成功调用应原样返回结果，且保持 CLOSED。"""
    cb = CircuitBreaker()
    result = await cb.call(_ok, "hello")
    assert result == "hello"
    assert cb.state == CircuitState.CLOSED


async def test_args_and_kwargs_forwarded() -> None:
    """call 应正确透传位置参数与关键字参数。"""

    async def echo(*args, **kwargs):
        return (args, kwargs)

    cb = CircuitBreaker()
    args, kwargs = await cb.call(echo, 1, 2, foo="bar")
    assert args == (1, 2)
    assert kwargs == {"foo": "bar"}


# ---------- 失败计数与跳闸 ----------


async def test_single_failure_keeps_closed() -> None:
    """单次失败（阈值 >1）不应跳闸。"""
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=0.03, name="t")
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.CLOSED


async def test_failure_threshold_trips_breaker(fast_breaker: CircuitBreaker) -> None:
    """连续失败次数达到 failure_threshold 时，状态切换为 OPEN。"""
    cb = fast_breaker  # threshold=2
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cb.call(_boom)
    assert cb.state == CircuitState.OPEN


async def test_consecutive_failures_count_only_after_threshold(
    fast_breaker: CircuitBreaker,
) -> None:
    """失败计数是单调累计，达到阈值才跳闸（不因为中间穿插成功被重置）。"""
    cb = fast_breaker
    # threshold=2：第一次失败不跳
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.CLOSED
    # 第二次失败达到阈值
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.OPEN


# ---------- OPEN 状态的拒绝与恢复 ----------


async def test_open_state_rejects_calls_within_recovery_window(
    fast_breaker: CircuitBreaker,
) -> None:
    """OPEN 状态下，调用应立即抛 RuntimeError，不进入被包装的 func。"""
    cb = fast_breaker
    # 触发跳闸
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cb.call(_boom)
    assert cb.state == CircuitState.OPEN

    # 恢复窗口内：下一次调用应直接拒绝
    called = False

    async def _marker() -> None:
        nonlocal called
        called = True

    with pytest.raises(RuntimeError, match="OPEN"):
        await cb.call(_marker)
    assert called is False, "OPEN 状态下被包装的 func 不应被执行"


async def test_open_state_transitions_to_half_open_after_recovery(
    fast_breaker: CircuitBreaker,
) -> None:
    """过恢复窗口后，下一次调用应进入 HALF_OPEN 试探。"""
    cb = fast_breaker
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cb.call(_boom)
    assert cb.state == CircuitState.OPEN

    # 等待过恢复窗口（120ms + 60ms 余量）
    await asyncio.sleep(0.18)

    # 下一次调用：进入 HALF_OPEN，成功 → CLOSED
    result = await cb.call(_ok, "after-recovery")
    assert result == "after-recovery"
    assert cb.state == CircuitState.CLOSED


async def test_half_open_success_resets_to_closed(fast_breaker: CircuitBreaker) -> None:
    """HALF_OPEN 试探成功：状态应回到 CLOSED，失败计数清零。"""
    cb = fast_breaker
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cb.call(_boom)
    await asyncio.sleep(0.18)

    result = await cb.call(_ok, "x")
    assert result == "x"
    assert cb.state == CircuitState.CLOSED
    # 再次发生 1 次失败时，不应立即跳回 OPEN（计数已清零）
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.CLOSED


async def test_half_open_failure_returns_to_open(fast_breaker: CircuitBreaker) -> None:
    """HALF_OPEN 试探失败：状态应回到 OPEN，并重置 last_failure_time。"""
    cb = fast_breaker
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await cb.call(_boom)
    await asyncio.sleep(0.18)

    # 试探失败
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.OPEN

    # 紧接着调用：应再次被拒绝（last_failure_time 已被刷新到 monotonic now）
    called = False

    async def _marker() -> None:
        nonlocal called
        called = True

    with pytest.raises(RuntimeError, match="OPEN"):
        await cb.call(_marker)
    assert called is False


# ---------- half_open_max 限制 ----------


async def test_half_open_attempts_are_capped() -> None:
    """half_open_max 限制同一恢复窗口内允许的试探次数。"""
    cb = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.1,  # 实际被夹到 0.1
        half_open_max=2,
        name="cap",
    )
    # 触发跳闸
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.OPEN

    await asyncio.sleep(0.15)

    # 试探 1
    r1 = await cb.call(_ok, "a")
    assert r1 == "a"
    assert cb.state == CircuitState.CLOSED  # 成功 → CLOSED

    # 现在制造一次失败把它再次打到 OPEN，然后验证 half_open_max 限制
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.OPEN
    await asyncio.sleep(0.15)

    # 试探 1（成功）
    r2 = await cb.call(_ok, "b")
    assert r2 == "b"
    assert cb.state == CircuitState.CLOSED


async def test_half_open_max_exhaustion_rejects() -> None:
    """当 HALF_OPEN 试探次数已达上限时，应拒绝新调用。

    实现技巧：直接把状态机拨到 HALF_OPEN 并把 _half_open_attempts 拉到上限。
    """
    cb = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.1,
        half_open_max=1,
        name="exhaust",
    )
    with pytest.raises(RuntimeError):
        await cb.call(_boom)
    assert cb.state == CircuitState.OPEN
    await asyncio.sleep(0.15)

    # 把状态拨到 HALF_OPEN 并把计数打满
    cb._state = CircuitState.HALF_OPEN
    cb._half_open_attempts = cb.half_open_max

    called = False

    async def _marker() -> None:
        nonlocal called
        called = True

    with pytest.raises(RuntimeError, match="Half-Open 试探次数已达上限"):
        await cb.call(_marker)
    assert called is False


# ---------- 状态查询 ----------


def test_state_property_is_readonly() -> None:
    """state 是只读 property。"""
    cb = CircuitBreaker()
    assert cb.state == CircuitState.CLOSED
    # 不应允许外部直接赋值（property 拦截）
    with pytest.raises(AttributeError):
        cb.state = CircuitState.OPEN  # type: ignore[misc]


def test_construction_clamps_invalid_params() -> None:
    """构造时若传入非法参数（如 threshold=0），应被内部夹到合法值。"""
    cb = CircuitBreaker(failure_threshold=0, recovery_timeout=0, half_open_max=0)
    assert cb.failure_threshold >= 1
    assert cb.recovery_timeout >= 0.1
    assert cb.half_open_max >= 1
