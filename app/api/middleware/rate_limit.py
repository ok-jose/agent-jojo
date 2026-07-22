"""Redis 限流（固定窗口）。

设计要点：
- 用 Fixed Window counter（INCR + EXPIRE），简单原子
- 客户端标识优先级：API key 前 12 字符（hash 形式） > 客户端 IP
  - 注意：这种 hash 不抗碰撞攻击，但生产场景用 hash 主要是为了审计
- 关闭开关：rate_limit_enabled=False 时直接放行（dev 模式默认）
- Redis 连不上时 fail-open：让请求通过，记录 warning。比 fail-closed 更合理

后接路由：app/api/routes/* 全部加到 dependencies=[..., Depends(rate_limit)]
与 require_api_key 叠加（rate limit 在后，确保未授权请求不会消耗 limit）。
"""

from __future__ import annotations

import hashlib
import time

import redis.asyncio as aioredis
from fastapi import HTTPException, Request, status
from loguru import logger

from app.config import get_settings

# 模块级单例：避免每个请求都建立 Redis 连接
_redis_client = None


async def get_redis_client():
    """懒加载 Redis client（单例）。Redis URL 从 settings.redis_url 读。"""
    global _redis_client
    if _redis_client is None:
        settings = get_settings()
        _redis_client = aioredis.from_url(
            settings.redis_url, decode_responses=True
        )
    return _redis_client


def _client_id(request: Request, api_key: str | None) -> str:
    """提取限流 client_id。API key 优先，回退到 IP。"""
    if api_key:
        # 截取前 12 字符做 SHA256 取前 16 hex，方便审计而避免泄漏完整 key
        h = hashlib.sha256(api_key.encode()).hexdigest()[:16]
        return f"key:{h}"
    if request.client and request.client.host:
        return f"ip:{request.client.host}"
    return "ip:unknown"


async def rate_limit(request: Request) -> None:
    """FastAPI Depends：检查是否超限。失败抛 429。

    - settings.rate_limit_enabled=False 直接放行
    - 用 fixed window counter：INCR + EXPIRE pipelines
    - 超限返回 429 + Retry-After（= 窗口剩余秒数）
    """
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return

    redis = await get_redis_client()
    api_key = request.headers.get("x-api-key") or _bearer_token(
        request.headers.get("authorization", "")
    )
    client_id = _client_id(request, api_key)

    # 窗口 key：按 window-size 切分（同窗口内共用一个 key）
    window_s = settings.rate_limit_window_seconds
    now = int(time.time())
    window_marker = now // window_s
    # 窗口结束时间（用于 Retry-After）
    window_end = (window_marker + 1) * window_s

    key = f"rl:{client_id}:{window_s}:{window_marker}"
    try:
        pipe = redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, window_s)
        count, _ = await pipe.execute()
    except Exception as exc:
        # Redis 不可用 → fail-open（记 warning，不阻断）
        logger.warning("rate_limit Redis 不可用, fail-open: {}", exc)
        return

    if count > settings.rate_limit_per_window:
        retry_after = max(window_end - now, 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"rate limit exceeded ({count}/{settings.rate_limit_per_window}"
                f" per {window_s}s)"
            ),
            headers={"Retry-After": str(retry_after)},
        )


def _bearer_token(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:]
    return None
