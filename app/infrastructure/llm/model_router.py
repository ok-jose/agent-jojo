"""多模型路由器：优先级调度、加权选择与自动降级。

Stage 1 增强：每次 chat 调用记录结构化 span（model_id / tokens / cost / latency /
失败原因），供可观测 MVP 使用。trace_id 与 tracer 实例由 caller 通过参数注入，
未注入时维持原行为（向后兼容）。
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from loguru import logger
from openai import APIError, AsyncOpenAI, RateLimitError
from pydantic import BaseModel
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.cost_calculator import calc_cost
from app.infrastructure.llm.types import ModelProvider


class LLMResponse(BaseModel):
    """统一 LLM 响应结构。"""

    content: str = ""
    model_id: str = ""
    usage: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None


@dataclass
class ModelConfig:
    """单路模型配置。"""

    model_id: str
    api_key: str
    base_url: str | None = None
    provider: ModelProvider = ModelProvider.OPENAI
    priority: int = 0
    weight: float = 1.0
    extra: dict[str, Any] = field(default_factory=dict)


def _classify_failure_reason(exc: BaseException) -> str:
    """把异常归类为结构化失败原因（用于 trace span）。"""
    if isinstance(exc, RateLimitError):
        return "rate_limit"
    if isinstance(exc, APIError):
        # OpenAI SDK 的 APIError 暴露 status_code（如 5xx / 4xx）
        status = getattr(exc, "status_code", None)
        if status and 500 <= int(status) < 600:
            return "server_error"
        return "api_error"
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout"
    if isinstance(exc, RuntimeError) and "熔断器" in str(exc):
        return "circuit_open"
    return "unexpected"


class ModelRouter:
    """多模型路由器：支持优先级调度、负载均衡（同优先级加权随机）、自动降级。

    可观测集成（Stage 1）：
    - chat() / _try_model() 接受可选 trace_id + tracer 参数
    - 注入 model_router.chat span（含 candidates / 选中的 model / 降级次数 / 最终结果）
    - 每个候选调用再开 llm.call 子 span
      （含 model_id / tokens / cost_usd / latency_ms / http_status）
    - 降级 / 熔断跳闸 / 重试用 span.events 时间序列记录
    """

    def __init__(
        self,
        model_configs: list[ModelConfig],
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 60.0,
    ) -> None:
        if not model_configs:
            raise ValueError("model_configs 不能为空")

        self._configs = sorted(model_configs, key=lambda c: c.priority)
        self._breakers: dict[str, CircuitBreaker] = {}
        for cfg in self._configs:
            self._breakers[cfg.model_id] = CircuitBreaker(
                failure_threshold=failure_threshold,
                recovery_timeout=recovery_timeout,
                name=f"llm:{cfg.model_id}",
            )
        self._clients: dict[str, AsyncOpenAI] = {}
        for cfg in self._configs:
            kwargs: dict[str, Any] = {"api_key": cfg.api_key}
            if cfg.base_url:
                kwargs["base_url"] = cfg.base_url
            kwargs["timeout"] = httpx.Timeout(600.0, connect=30.0)
            self._clients[cfg.model_id] = AsyncOpenAI(**kwargs)

    def _select_candidates(
        self,
        model_preference: str | None,
    ) -> list[ModelConfig]:
        """按优先级分组，在同优先级内按权重随机排序，形成候选列表。"""
        if model_preference:
            exact = [c for c in self._configs if c.model_id == model_preference]
            if exact:
                return exact

        by_prio: dict[int, list[ModelConfig]] = {}
        for cfg in self._configs:
            by_prio.setdefault(cfg.priority, []).append(cfg)

        ordered: list[ModelConfig] = []
        for prio in sorted(by_prio.keys()):
            group = by_prio[prio]
            # 同优先级内按权重做随机排序（权重越大越容易被排到前面）
            scored = [(cfg, random.random() ** (1.0 / max(cfg.weight, 0.01))) for cfg in group]
            scored.sort(key=lambda x: -x[1])
            ordered.extend(cfg for cfg, _ in scored)
        return ordered or list(self._configs)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model_preference: str | None = None,
        *,
        trace_id: str | None = None,
        tracer: Any | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        """智能路由到合适模型；失败时按候选顺序自动降级。

        Args:
            messages: OpenAI 兼容消息列表。
            model_preference: 显式指定 model（业务 override 优先）。
            trace_id: 链路追踪 ID（None 表示不记录 trace）。
            tracer: Tracer 实例（None 表示不记录 trace）。
        """
        candidates = self._select_candidates(model_preference)
        last_error: Exception | None = None
        fallbacks = 0  # 已跳过的候选数（即降级次数）

        # 包一个 root span（只有传 trace_id + tracer 才记录）
        span: Any | None = None
        if trace_id and tracer is not None:
            span = tracer.start_child_span(
                trace_id,
                "model_router.chat",
                attributes={
                    "model_preference": model_preference,
                    "candidates": [c.model_id for c in candidates],
                    "messages_count": len(messages),
                },
            )

        try:
            for cfg in candidates:
                breaker = self._breakers[cfg.model_id]

                # 记录"开始尝试"事件
                if span is not None:
                    tracer.add_event(
                        span,
                        "model_attempt",
                        {
                            "model_id": cfg.model_id,
                            "priority": cfg.priority,
                            "weight": cfg.weight,
                            "breaker_state": breaker.state.value,
                            "fallback_index": fallbacks,
                        },
                    )

                try:
                    result = await breaker.call(
                        self._try_model,
                        cfg.model_id,
                        messages,
                        trace_id=trace_id,
                        tracer=tracer,
                        span_parent=span,
                        **kwargs,
                    )
                    # 成功：在 root span 上记录结果
                    if span is not None:
                        tracer.set_attributes(
                            span,
                            {
                                "success": True,
                                "selected_model": cfg.model_id,
                                "fallbacks": fallbacks,
                                "prompt_tokens": (result.usage or {}).get("prompt_tokens", 0),
                                "completion_tokens": (result.usage or {}).get(
                                    "completion_tokens", 0
                                ),
                                "total_tokens": (result.usage or {}).get("total_tokens", 0),
                                "cost_usd": round(
                                    calc_cost(
                                        cfg.model_id,
                                        (result.usage or {}).get("prompt_tokens", 0),
                                        (result.usage or {}).get("completion_tokens", 0),
                                    ),
                                    8,
                                ),
                            },
                        )
                        tracer.end_span(span)
                    return result
                except RuntimeError as exc:
                    last_error = exc
                    fallbacks += 1
                    reason = _classify_failure_reason(exc)
                    if span is not None:
                        tracer.add_event(
                            span,
                            "model_skipped",
                            {
                                "model_id": cfg.model_id,
                                "reason": reason,
                                "error": str(exc),
                            },
                        )
                    logger.warning("模型 [{}] 被熔断跳过: {}", cfg.model_id, exc)
                except (TimeoutError, APIError, RateLimitError) as exc:
                    last_error = exc
                    fallbacks += 1
                    reason = _classify_failure_reason(exc)
                    if span is not None:
                        tracer.add_event(
                            span,
                            "model_skipped",
                            {
                                "model_id": cfg.model_id,
                                "reason": reason,
                                "error": str(exc),
                            },
                        )
                    logger.warning("模型 [{}] 调用失败，尝试降级: {}", cfg.model_id, exc)
                except Exception as exc:
                    last_error = exc
                    fallbacks += 1
                    reason = _classify_failure_reason(exc)
                    if span is not None:
                        tracer.add_event(
                            span,
                            "model_skipped",
                            {
                                "model_id": cfg.model_id,
                                "reason": reason,
                                "error": str(exc),
                            },
                        )
                    logger.exception("模型 [{}] 未预期错误: {}", cfg.model_id, exc)

            # 所有候选失败
            msg = "所有候选模型均不可用"
            final_error: RuntimeError
            if last_error is not None:
                final_error = RuntimeError(msg)
                final_error.__cause__ = last_error
            else:
                final_error = RuntimeError(msg)

            if span is not None:
                tracer.set_attributes(
                    span,
                    {
                        "success": False,
                        "fallbacks": fallbacks,
                        "error": msg,
                    },
                )
                tracer.end_span(span, error=final_error)
            raise final_error

        except Exception as exc:
            # 兜底：万一 span 还没 end（不太可能，但防御性处理）
            if span is not None and span.end_time is None:
                tracer.end_span(span, error=exc)
            raise

    async def _try_model(
        self,
        model_id: str,
        messages: list[dict[str, Any]],
        *,
        trace_id: str | None = None,
        tracer: Any | None = None,
        span_parent: Any | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        """尝试调用指定模型（经熔断器包装，不在此处重复熔断逻辑）。

        对 429 / 5xx / 网络瞬时错误做指数退避重试（1s, 2s, 4s，最多 3 次），
        给上游限流或短暂抖动留缓冲，避免直接把单次 429 抛到调用方。
        """
        client = self._clients[model_id]
        temperature = kwargs.pop("temperature", 0.7)
        max_tokens = kwargs.pop("max_tokens", None)

        params: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            params["max_tokens"] = max_tokens
        params.update(kwargs)

        # 单次 LLM 调用的子 span（精确记录 latency / tokens / cost）
        model_span: Any | None = None
        if trace_id and tracer is not None:
            model_span = tracer.start_child_span(
                trace_id,
                "llm.call",
                parent_span_id=span_parent.span_id if span_parent is not None else None,
                attributes={
                    "model_id": model_id,
                    "messages_count": len(messages),
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                },
            )

        t0 = time.perf_counter()
        last_exc: BaseException | None = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=1, min=1, max=10),
                retry=retry_if_exception_type((RateLimitError, APIError, asyncio.TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    n = attempt.retry_state.attempt_number
                    if model_span is not None and n > 1:
                        tracer.add_event(
                            model_span,
                            "retry_attempt",
                            {"attempt": n},
                        )
                    try:
                        resp = await client.chat.completions.create(**params)
                    except (TimeoutError, RateLimitError, APIError) as exc:
                        # 仅在不是最后一次时打 warn，避免最后一次重试时也刷日志
                        if n < 3:
                            logger.warning(
                                "模型 [{}] 调用失败（{}/3 重试）: {}",
                                model_id,
                                n,
                                exc,
                            )
                        raise
        except RetryError as exc:
            # tenacity 在 reraise=True 时不会包成 RetryError，这里是兜底
            logger.exception("模型 [{}] 重试耗尽仍失败", model_id)
            last_exc = exc.last_attempt.exception() if exc.last_attempt else exc
            self._finalize_model_span(
                tracer, model_span, model_id, t0, success=False, error=last_exc
            )
            raise last_exc  # type: ignore[misc]
        except Exception as exc:
            logger.exception("OpenAI 兼容接口调用失败 model_id={}", model_id)
            last_exc = exc
            self._finalize_model_span(tracer, model_span, model_id, t0, success=False, error=exc)
            raise

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        choice = resp.choices[0] if resp.choices else None
        content = (choice.message.content or "") if choice else ""
        usage: dict[str, Any] | None = None
        cost_usd = 0.0
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        if resp.usage:
            prompt_tokens = int(resp.usage.prompt_tokens or 0)
            completion_tokens = int(resp.usage.completion_tokens or 0)
            total_tokens = int(resp.usage.total_tokens or 0)
            usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }
            cost_usd = round(calc_cost(model_id, prompt_tokens, completion_tokens), 8)

        self._finalize_model_span(
            tracer,
            model_span,
            model_id,
            t0,
            success=True,
            error=None,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
        )

        return LLMResponse(
            content=content,
            model_id=model_id,
            usage=usage,
            raw=resp.model_dump() if hasattr(resp, "model_dump") else None,
        )

    @staticmethod
    def _finalize_model_span(
        tracer: Any,
        span: Any,
        model_id: str,
        t0: float,
        *,
        success: bool,
        error: BaseException | None,
        latency_ms: float | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        """统一给 llm.call span 收尾：写属性 + end_span。"""
        if span is None:
            return
        attrs: dict[str, Any] = {"model_id": model_id, "success": success}
        if latency_ms is not None:
            attrs["latency_ms"] = latency_ms
        if prompt_tokens:
            attrs["prompt_tokens"] = prompt_tokens
        if completion_tokens:
            attrs["completion_tokens"] = completion_tokens
        if total_tokens:
            attrs["total_tokens"] = total_tokens
        if cost_usd:
            attrs["cost_usd"] = cost_usd
        tracer.set_attributes(span, attrs)
        tracer.end_span(span, error=str(error) if error is not None else None)
