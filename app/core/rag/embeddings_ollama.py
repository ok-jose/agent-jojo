"""Ollama 嵌入服务适配器：OpenAI 兼容协议，本地推理零成本。

通过 ollama 服务暴露的 OpenAI 兼容 `/v1/embeddings` 端点，
把异步 HTTP 调用包装成 sentence-transformers 风格的同步 `embed_query` 接口，
对项目里现有的 `EmbeddingProtocol` 透明。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

from loguru import logger
from openai import AsyncOpenAI


class OllamaEmbedding:
    """sentence-transformers 风格同步接口 + ollama OpenAI 兼容异步底层。

    用法：
        emb = OllamaEmbedding(model="bge-m3", base_url="http://localhost:11434/v1")
        vec = emb.embed_query("要编码的文本")  # list[float]，1024 维
    """

    def __init__(
        self,
        model: str = "bge-m3",
        base_url: str = "http://localhost:11434/v1",
        timeout: float = 60.0,
    ) -> None:
        self._model = model
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key="ollama",  # ollama 不校验 key，任意非空字符串即可
            timeout=timeout,
        )
        # 用于在已有事件循环里跑同步入口（FastAPI 场景）
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ollama-emb")
        logger.info("OllamaEmbedding 初始化 model={} base_url={}", model, base_url)

    def embed_query(self, text: str) -> list[float]:
        """sentence-transformers 风格同步入口。"""
        try:
            asyncio.get_running_loop()
            # 已在事件循环（FastAPI 请求线程）—— 用线程池把异步调用转同步
            future = self._executor.submit(asyncio.run, self._aembed(text))
            return future.result()
        except RuntimeError:
            # 没有事件循环（独立脚本/测试）—— 直接 asyncio.run
            return asyncio.run(self._aembed(text))

    async def _aembed(self, text: str) -> list[float]:
        """真正的 ollama 异步调用。"""
        resp = await self._client.embeddings.create(model=self._model, input=text)
        return list(resp.data[0].embedding)
