"""回归测试：chat.py::chat 不应在 sync 的 _should_use_rag 上 await。

曾经 commit 7c21bc0 把 _should_use_rag 从 async def 改成 def，但 chat.py
留了 await 关键字在调用点上 —— 内部 E2E 调用会抛 TypeError。
本测试通过 ASGITransport 走 openai_compat 间接打 /chat 路径，
路由级跑通则证明 await 已正确清掉。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes.openai_compat import router as openai_router
from app.api.routes.chat import router as chat_router


@pytest.mark.asyncio
async def test_openai_compat_to_chat_hop_with_sync_should_use_rag():
    """openai_compat → /chat 跑通；fix 回归 TypeError。

    关键：synchronously invoke _should_use_rag。
    之前 await bool 抛 TypeError；现在必须 200 或 OpenAI 客户端错误（如 LLM
    unavailable），但**绝不能** 500 with "object bool can't be used in 'await'"。
    """
    app = FastAPI()
    app.include_router(openai_router)
    app.include_router(chat_router, prefix="/api/v1")
    app.state.api_prefix = "/api/v1"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        r = await c.post("/v1/chat/completions", json={
            "model": "fake",
            "messages": [{"role": "user", "content": "hello"}],
        })
    # 期望 500（因为 _build_router 找不到真 key/LLM），但**不能** 是"object bool"
    # 如果出现该错误则说明 _should_use_rag 又被错误地 await 了
    detail = ""
    if r.status_code != 200:
        detail = r.json().get("detail", "")
    assert "object bool" not in detail, (
        f"_should_use_rag 被错误地 await 了：{r.status_code} {detail[:200]}"
    )
