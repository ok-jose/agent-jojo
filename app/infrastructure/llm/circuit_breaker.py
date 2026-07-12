"""三态熔断器：保护下游服务免受连续失败冲击。

Stage 1 增强：通过可选 on_state_change 回调上报 state 变化（closed→open→half_open）
与失败信息，调用方把回调接到 tracer 上记录 span 事件。breaker 本身不依赖 tracer，
保持单一职责。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any, TypeVar

from loguru import logger

T = TypeVar("T")

# state 变化回调签名：(event_name, attributes_dict) -> None
StateChangeCallback = Callable[[str, dict[str, Any]], None]


class CircuitState(StrEnum):
    """熔断器状态：关闭（正常）、打开（拒绝）、半开（试探）。"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """三态熔断器：Closed → Open → Half-Open。

    - Closed：正常放行，累计失败次数；
    - Open：快速失败，等待恢复超时后进入 Half-Open；
    - Half-Open：允许有限次试探调用，成功则关闭，失败则重新打开。
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 60.0,
        half_open_max: int = 3,
        name: str = "default",
        on_state_change: StateChangeCallback | None = None,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout = max(0.1, recovery_timeout)
        self.half_open_max = max(1, half_open_max)
        self.name = name
        self._on_state_change = on_state_change

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time: float | None = None
        self._half_open_attempts = 0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        """当前熔断状态（只读）。"""
        return self._state

    @property
    def failure_count(self) -> int:
        """当前连续失败计数（只读）。"""
        return self._failure_count

    def _emit(self, event_name: str, **attrs: Any) -> None:
        """触发 state 变化回调（线程/协程安全的最简实现：直接调用）。"""
        if self._on_state_change is None:
            return
        try:
            self._on_state_change(event_name, {"name": self.name, **attrs})
        except Exception:  # noqa: BLE001
            # 回调失败不应影响主流程
            logger.exception("CircuitBreaker[{}] on_state_change 回调失败", self.name)

    def _should_trip(self) -> bool:
        """是否应因失败次数达到阈值而跳闸（打开）。"""
        return self._failure_count >= self.failure_threshold

    def _should_attempt_reset(self) -> bool:
        """Open 状态下是否已过恢复窗口，可进入 Half-Open 试探。"""
        if self._last_failure_time is None:
            return True
        return (time.monotonic() - self._last_failure_time) >= self.recovery_timeout

    def _record_success(self) -> None:
        """记录成功：关闭熔断并清零失败计数。"""
        prev_state = self._state
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._half_open_attempts = 0
        self._last_failure_time = None
        if prev_state != CircuitState.CLOSED:
            self._emit(
                "circuit_close",
                from_state=prev_state.value,
                failure_count=0,
            )
            logger.info("熔断器 [{}] 恢复为 CLOSED", self.name)

    def _record_failure(self, error: BaseException | None = None) -> None:
        """记录失败：更新计数与时间戳，必要时打开熔断。"""
        self._failure_count += 1
        self._last_failure_time = time.monotonic()
        prev_state = self._state
        if self._state == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._half_open_attempts = 0
            logger.warning(
                "熔断器 [{}] Half-Open 试探失败，重新打开 circuit",
                self.name,
            )
            self._emit(
                "circuit_open",
                from_state=prev_state.value,
                failure_count=self._failure_count,
                error=str(error) if error else None,
                reason="half_open_failed",
            )
        elif self._should_trip():
            self._state = CircuitState.OPEN
            logger.error(
                "熔断器 [{}] 已达失败阈值 {}，状态切换为 OPEN",
                self.name,
                self.failure_threshold,
            )
            self._emit(
                "circuit_open",
                from_state=prev_state.value,
                failure_count=self._failure_count,
                error=str(error) if error else None,
                reason="threshold_reached",
            )

    async def call(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """通过熔断器异步调用函数。"""
        async with self._lock:
            if self._state == CircuitState.OPEN:
                if self._should_attempt_reset():
                    prev_state = self._state
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_attempts = 0
                    logger.info("熔断器 [{}] 进入 Half-Open 试探", self.name)
                    self._emit(
                        "circuit_half_open",
                        from_state=prev_state.value,
                    )
                else:
                    self._emit(
                        "circuit_reject",
                        reason="still_open",
                    )
                    raise RuntimeError(f"熔断器 [{self.name}] 处于 OPEN 状态，拒绝调用")

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_attempts >= self.half_open_max:
                    self._emit(
                        "circuit_reject",
                        reason="half_open_max",
                    )
                    raise RuntimeError(f"熔断器 [{self.name}] Half-Open 试探次数已达上限")
                self._half_open_attempts += 1

        try:
            result = await func(*args, **kwargs)
        except Exception as exc:
            async with self._lock:
                self._record_failure(exc)
            logger.exception("熔断器 [{}] 包裹调用失败: {}", self.name, exc)
            raise

        async with self._lock:
            self._record_success()

        return result
