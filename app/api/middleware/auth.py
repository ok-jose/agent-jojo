"""API key 鉴权依赖。

设计原则：
- 默认关闭（`api_key_required=False` 让 dev 直接跑，不需要任何 token）
- 生产环境通过 env API_KEY + api_key_required=True 启用
- Token 来源优先级：X-API-Key header > Authorization Bearer
- 比较用 secrets.compare_digest 防时序攻击
- 失败返回 401 含 WWW-Authenticate header
"""

from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, status

from app.config import get_settings


def _extract_key(
    x_api_key: str | None,
    authorization: str | None,
) -> str | None:
    if x_api_key:
        return x_api_key
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:]
    return None


def require_api_key(
    x_api_key: str | None = Header(default=None, include_in_schema=False),
    authorization: str | None = Header(default=None, include_in_schema=False),
) -> None:
    """FastAPI Depends：检查 X-API-Key（或 Bearer）。失败抛 401。

    当 settings.api_key_required=False 时直接放行（开发模式）。
    """
    settings = get_settings()
    if not settings.api_key_required:
        return
    expected = settings.api_key
    if not expected:
        # 配置错误：要求 auth 但没配 key
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="server misconfigured: api_key_required=True but api_key is empty",
        )
    provided = _extract_key(x_api_key, authorization)
    if provided is None or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing API key",
            headers={"WWW-Authenticate": "ApiKey"},
        )
