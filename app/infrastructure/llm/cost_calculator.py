"""LLM 调用成本计算器。

按 model_id 查 pricing table，计算单次 chat 的 prompt + completion token 成本。
Pricing 优先用环境变量覆盖，其次内置默认表；未知模型返回 0.0（不阻塞主流程）。

环境变量覆盖示例（单位：元 / 1K tokens）：
    export MODEL_PRICING_DEEPSEEK_CHAT_PROMPT=0.00000027
    export MODEL_PRICING_DEEPSEEK_CHAT_COMPLETION=0.0000011

注：以下默认价格基于各厂商 2026 年公开价目表整理，仅用于本地开发与演示。
    生产环境请用环境变量显式覆盖，避免被默认值误导。
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPricing:
    """单模型定价（元 / 1K tokens）。"""

    prompt: float
    completion: float


# 内置默认定价（2026-07；来源：各厂商官方公开价目表，单位：元 / 1K tokens）
DEFAULT_PRICING: dict[str, ModelPricing] = {
    # DeepSeek
    "deepseek-chat": ModelPricing(prompt=0.00000027, completion=0.0000011),
    "deepseek-reasoner": ModelPricing(prompt=0.00000055, completion=0.00219),
    # 通义千问
    "qwen-plus": ModelPricing(prompt=0.000004, completion=0.000012),
    "qwen-turbo": ModelPricing(prompt=0.0000003, completion=0.0000006),
    "qwen-max": ModelPricing(prompt=0.00002, completion=0.00006),
    "qwen-long": ModelPricing(prompt=0.0000005, completion=0.000002),
    # OpenAI（按 2026-07 估算）
    "gpt-4o": ModelPricing(prompt=0.000015, completion=0.00006),
    "gpt-4o-mini": ModelPricing(prompt=0.00000015, completion=0.0000006),
    "gpt-4.1": ModelPricing(prompt=0.000014, completion=0.000056),
    "gpt-4.1-mini": ModelPricing(prompt=0.0000003, completion=0.0000012),
    "o3": ModelPricing(prompt=0.00007, completion=0.00028),
    "o4-mini": ModelPricing(prompt=0.0000008, completion=0.0000032),
    # Anthropic Claude（按 2026-07 估算）
    "claude-sonnet-4-5": ModelPricing(prompt=0.000021, completion=0.000105),
    "claude-opus-4-1": ModelPricing(prompt=0.000105, completion=0.000525),
    # Anthropic via minimax（特殊协议，估算）
    "minimax-abab6.5s-chat": ModelPricing(prompt=0.000001, completion=0.000001),
    # LongCat（月之暗面，估算）
    "longcat-2.0-preview": ModelPricing(prompt=0.0000005, completion=0.000002),
    # 兜底：未知模型按 0 计算（不强失败）
}


def _normalize_model_id(model_id: str) -> str:
    """规范化 model_id 用于查表（去空白、lower）。"""
    return model_id.strip().lower()


def _load_env_pricing() -> dict[str, ModelPricing]:
    """从环境变量加载用户自定义 pricing。

    格式：MODEL_PRICING_<model_id_with_underscores>_{PROMPT|COMPLETION}=<float>
    例：MODEL_PRICING_DEEPSEEK_CHAT_PROMPT=0.00000027
    """
    custom: dict[str, ModelPricing] = {}
    prefix = "MODEL_PRICING_"
    for key, value in os.environ.items():
        if not key.startswith(prefix):
            continue
        try:
            suffix, kind = key[len(prefix) :].rsplit("_", 1)
            if kind not in ("PROMPT", "COMPLETION"):
                continue
            model_id = suffix.lower().replace("_", "-")
            price = float(value)
        except (ValueError, AttributeError):
            continue
        existing = custom.get(model_id, ModelPricing(prompt=0.0, completion=0.0))
        if kind == "PROMPT":
            custom[model_id] = ModelPricing(prompt=price, completion=existing.completion)
        else:
            custom[model_id] = ModelPricing(prompt=existing.prompt, completion=price)
    return custom


# 全局 pricing table：用户自定义覆盖默认
_PRICING: dict[str, ModelPricing] = {**_load_env_pricing(), **DEFAULT_PRICING}


def calc_cost(
    model_id: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    """计算单次 chat 调用的成本（单位：元）。

    Args:
        model_id: 模型标识（如 "deepseek-chat"）。
        prompt_tokens: 输入 token 数。
        completion_tokens: 输出 token 数。

    Returns:
        成本（元）。未知模型返回 0.0，不抛异常。
    """
    pricing = _PRICING.get(_normalize_model_id(model_id))
    if pricing is None:
        return 0.0
    # pricing 是元/1K tokens，tokens 是实际数量
    return pricing.prompt * prompt_tokens / 1000.0 + pricing.completion * completion_tokens / 1000.0


def known_models() -> list[str]:
    """列出当前 pricing table 里的所有模型（调试用）。"""
    return sorted(_PRICING.keys())


def reload_pricing() -> None:
    """重新从环境变量加载 pricing（用于测试或动态调价场景）。"""
    global _PRICING
    _PRICING = {**_load_env_pricing(), **DEFAULT_PRICING}
