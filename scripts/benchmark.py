"""LLM 性能基准测试：单请求延迟分位、并发吞吐、模型 token 成本。

目的
----
- 简历作品用，体现 LLM 工程化意识：能选模型、能算成本、能压并发。
- 输出 RPS / P99 / token 单价 / 单次成本，作为后续模型路由/容量评估的事实基础。

覆盖场景
--------
1. 单请求延迟（sequential）：对同一 prompt 串行发 N 次，取 P50 / P95 / P99。
2. 并发吞吐：在 10 / 50 / 100 三档并发下测 RPS 与 P99。
3. 模型 token 成本：把同一 prompt 发到多模型（含虚拟计价），输出
   prompt/completion token 数与单次 USD 成本。

输出
----
- 控制台：tabulate 表格
- scripts/benchmark_results.json：完整结果（结构化，便于 CI 对比）
- docs/BENCHMARK.md：人类可读的 Markdown 报告

依赖
----
项目已有 httpx / openai / dotenv；本脚本额外需要 tabulate（已写入依赖前先
`uv pip install tabulate`，后续 CI/容器化时建议写入 pyproject.toml）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from tabulate import tabulate

# ---------- 常量 ----------

# 项目根目录（脚本位于 scripts/ 下）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOTENV = PROJECT_ROOT / ".env"

# 各模型 token 单价（USD / 1K tokens），以官方公开价为准
# 找不到合适定价的模型统一置 0.0，输出会显式标注
MODEL_PRICING: dict[str, dict[str, Any]] = {
    "deepseek-chat": {
        "vendor": "DeepSeek",
        "prompt_per_1k": 0.00027,
        "completion_per_1k": 0.0011,
    },
    "deepseek-reasoner": {
        "vendor": "DeepSeek",
        "prompt_per_1k": 0.00055,
        "completion_per_1k": 0.00219,
    },
    "gpt-4o-mini": {
        "vendor": "OpenAI",
        "prompt_per_1k": 0.00015,
        "completion_per_1k": 0.0006,
    },
    "gpt-4o": {
        "vendor": "OpenAI",
        "prompt_per_1k": 0.005,
        "completion_per_1k": 0.015,
    },
    "LongCat-2.0-Preview": {
        "vendor": "LongCat",
        "prompt_per_1k": 0.0,
        "completion_per_1k": 0.0,
    },
}

# 默认基准 prompt：短、不会触发 deepseek 的长上下文差价，又足以让
# completion 不至于被截断。中文对齐国内简历场景。
DEFAULT_PROMPT = "请用两句话解释「AI Agent 多模型路由」的核心思想，并指明它解决的最关键问题是什么。"

# 并发压测档位
CONCURRENCY_LEVELS = (10, 50, 100)

# 每次对话固定生成 token 上限，避免 completion 长度把延迟方差拉大
MAX_TOKENS = 128

# 单次请求超时（秒）—— benchmark 不应被一个慢请求拖死
REQUEST_TIMEOUT_S = 120.0


# ---------- 数据结构 ----------


@dataclass
class SingleRequestResult:
    """单次请求结果：时延 + token + 是否成功。"""

    latency_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    success: bool = True
    error: str | None = None
    http_status: int | None = None


@dataclass
class ConcurrencyResult:
    """单档并发结果。"""

    concurrency: int
    total_requests: int
    successful: int
    failed: int
    wall_time_s: float
    rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    mean_ms: float
    prompt_tokens_total: int
    completion_tokens_total: int
    errors_sample: list[str] = field(default_factory=list)


@dataclass
class ModelCostResult:
    """单模型单次成本结果。"""

    model: str
    vendor: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    cost_usd: float
    prompt_price_per_1k: float
    completion_price_per_1k: float
    success: bool
    error: str | None = None


# ---------- 工具函数 ----------


def _load_env() -> dict[str, str]:
    """从 .env 加载凭证（不覆盖已存在的 shell 环境变量）。

    优先级：shell env > .env。pydantic-settings 走的是同套语义，
    保持一致便于本地/CI 切换。
    """
    if DEFAULT_DOTENV.exists():
        load_dotenv(DEFAULT_DOTENV, override=False)
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    api_base = os.environ.get("OPENAI_API_BASE", "").strip().rstrip("/")
    model = os.environ.get("OPENAI_MODEL", "").strip() or "deepseek-chat"
    if not api_key:
        print(
            "ERROR: 未找到 OPENAI_API_KEY。请在 .env 或 shell 中配置。",
            file=sys.stderr,
        )
        sys.exit(2)
    if not api_base:
        # 与 app/config.py 默认保持一致
        api_base = "https://api.openai.com/v1"
    return {"api_key": api_key, "api_base": api_base, "default_model": model}


def _percentiles(values: list[float], ps: tuple[float, ...] = (50, 95, 99)) -> dict[float, float]:
    """用 statistics.quantiles（exclusive 插值）算分位。"""
    if not values:
        return {p: 0.0 for p in ps}
    if len(values) == 1:
        return {p: values[0] for p in ps}
    q = statistics.quantiles(values, n=100, method="exclusive")
    # q[i] 对应 (i+1)/100 分位
    out: dict[float, float] = {}
    for p in ps:
        idx = max(0, min(len(q) - 1, int(p) - 1))
        out[p] = float(q[idx])
    return out


def _cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> tuple[float, float, float]:
    """根据 MODEL_PRICING 计算单次请求成本。返回 (cost, prompt_per_1k, completion_per_1k)。"""
    pricing = MODEL_PRICING.get(model, {"prompt_per_1k": 0.0, "completion_per_1k": 0.0})
    p_price = float(pricing.get("prompt_per_1k", 0.0))
    c_price = float(pricing.get("completion_per_1k", 0.0))
    cost = (prompt_tokens / 1000.0) * p_price + (completion_tokens / 1000.0) * c_price
    return cost, p_price, c_price


async def _send_one_chat(
    client: httpx.AsyncClient,
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
) -> SingleRequestResult:
    """发一次 chat.completions，精确计时（只计网络等待，不含本地构造）。"""
    url = f"{api_base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }
    t0 = time.perf_counter()
    try:
        resp = await client.post(url, json=body, headers=headers, timeout=REQUEST_TIMEOUT_S)
    except httpx.HTTPError as exc:
        return SingleRequestResult(
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            success=False,
            error=f"{type(exc).__name__}: {exc}",
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if resp.status_code >= 400:
        return SingleRequestResult(
            latency_ms=elapsed_ms,
            success=False,
            error=resp.text[:300] if resp.text else f"HTTP {resp.status_code}",
            http_status=resp.status_code,
        )

    try:
        data = resp.json()
        usage = data.get("usage", {}) or {}
        return SingleRequestResult(
            latency_ms=elapsed_ms,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            total_tokens=int(usage.get("total_tokens", 0)),
            success=True,
            http_status=resp.status_code,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        return SingleRequestResult(
            latency_ms=elapsed_ms,
            success=False,
            error=f"JSONDecodeError: {exc}",
            http_status=resp.status_code,
        )


# ---------- 三个核心场景 ----------


async def scenario_single_latency(
    client: httpx.AsyncClient,
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    n: int,
) -> tuple[list[SingleRequestResult], dict[str, float]]:
    """场景 1：单请求延迟（sequential，测基线延迟分布）。"""
    results: list[SingleRequestResult] = []
    for _ in range(n):
        r = await _send_one_chat(client, api_base, api_key, model, prompt)
        results.append(r)
    latencies = [r.latency_ms for r in results if r.success]
    pct = _percentiles(latencies)
    stats = {
        "n": n,
        "successful": len(latencies),
        "failed": n - len(latencies),
        "p50_ms": pct[50],
        "p95_ms": pct[95],
        "p99_ms": pct[99],
        "mean_ms": statistics.fmean(latencies) if latencies else 0.0,
        "max_ms": max(latencies) if latencies else 0.0,
    }
    return results, stats


async def scenario_concurrency(
    client: httpx.AsyncClient,
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    concurrency: int,
    total_requests: int,
) -> ConcurrencyResult:
    """场景 2：单档并发吞吐（用 Semaphore 控制并发数，wall-time 算 RPS）。"""
    sem = asyncio.Semaphore(concurrency)

    async def _one() -> SingleRequestResult:
        async with sem:
            return await _send_one_chat(client, api_base, api_key, model, prompt)

    t0 = time.perf_counter()
    tasks = [asyncio.create_task(_one()) for _ in range(total_requests)]
    results: list[SingleRequestResult] = await asyncio.gather(*tasks, return_exceptions=False)
    wall_s = time.perf_counter() - t0

    successes = [r for r in results if r.success]
    failed = [r for r in results if not r.success]
    latencies = [r.latency_ms for r in successes]
    pct = _percentiles(latencies)
    errors_sample = [r.error for r in failed[:3] if r.error]

    return ConcurrencyResult(
        concurrency=concurrency,
        total_requests=total_requests,
        successful=len(successes),
        failed=len(failed),
        wall_time_s=wall_s,
        rps=(len(successes) / wall_s) if wall_s > 0 else 0.0,
        p50_ms=pct[50],
        p95_ms=pct[95],
        p99_ms=pct[99],
        max_ms=max(latencies) if latencies else 0.0,
        mean_ms=statistics.fmean(latencies) if latencies else 0.0,
        prompt_tokens_total=sum(r.prompt_tokens for r in successes),
        completion_tokens_total=sum(r.completion_tokens for r in successes),
        errors_sample=errors_sample,
    )


async def scenario_model_cost(
    client: httpx.AsyncClient,
    api_base: str,
    api_key: str,
    api_base_default: str,
    api_key_default: str,
    models: list[str],
    prompt: str,
) -> list[ModelCostResult]:
    """场景 3：模型 token 成本对比。

    为避免"只有一个 base_url 跑所有模型"的假象：如果 model 名跟当前
    OPENAI_API_BASE 看起来不匹配（heuristic：vendor 名是否在 base_url 中），
    我们就只对 base_url 已识别的 vendor 跑，其他模型用占位 result 标注 skipped，
    避免误报。

    简化策略：使用同一个 api_base（项目配置的 OpenAI 兼容端点），但只对
    MODEL_PRICING 里登记了非零单价的模型跑（其余视为占位/未启用）。
    """
    out: list[ModelCostResult] = []
    unknown_pricing = {"vendor": "Unknown", "prompt_per_1k": 0.0, "completion_per_1k": 0.0}
    for m in models:
        pricing = MODEL_PRICING.get(m, unknown_pricing)
        p_price = float(pricing.get("prompt_per_1k", 0.0))
        c_price = float(pricing.get("completion_per_1k", 0.0))
        if p_price == 0.0 and c_price == 0.0:
            # 跳过无定价的模型，避免误报
            out.append(
                ModelCostResult(
                    model=m,
                    vendor=str(pricing.get("vendor", "Unknown")),
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    latency_ms=0.0,
                    cost_usd=0.0,
                    prompt_price_per_1k=0.0,
                    completion_price_per_1k=0.0,
                    success=False,
                    error="skipped: no pricing configured (model not in this benchmark scope)",
                )
            )
            continue

        r = await _send_one_chat(client, api_base, api_key, m, prompt)
        if not r.success:
            out.append(
                ModelCostResult(
                    model=m,
                    vendor=str(pricing.get("vendor", "Unknown")),
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    latency_ms=r.latency_ms,
                    cost_usd=0.0,
                    prompt_price_per_1k=p_price,
                    completion_price_per_1k=c_price,
                    success=False,
                    error=r.error or "request failed",
                )
            )
            continue

        cost, p_price, c_price = _cost_usd(m, r.prompt_tokens, r.completion_tokens)
        out.append(
            ModelCostResult(
                model=m,
                vendor=str(pricing.get("vendor", "Unknown")),
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                total_tokens=r.total_tokens,
                latency_ms=r.latency_ms,
                cost_usd=cost,
                prompt_price_per_1k=p_price,
                completion_price_per_1k=c_price,
                success=True,
            )
        )
    return out


# ---------- 报告生成 ----------


def _render_tables(
    single_stats: dict[str, float],
    concurrency_results: list[ConcurrencyResult],
    cost_results: list[ModelCostResult],
) -> dict[str, str]:
    """生成三段控制台/文档表格。"""
    # Table 1: 单请求延迟
    n = single_stats.get("n", 0)
    if n > 0:
        single_row = [
            n,
            single_stats.get("successful", 0),
            f"{single_stats.get('p50_ms', 0.0):.1f}",
            f"{single_stats.get('p95_ms', 0.0):.1f}",
            f"{single_stats.get('p99_ms', 0.0):.1f}",
            f"{single_stats.get('mean_ms', 0.0):.1f}",
            f"{single_stats.get('max_ms', 0.0):.1f}",
            single_stats.get("failed", 0),
        ]
    else:
        single_row = ["-", "-", "-", "-", "-", "-", "-", "-"]
    t1 = tabulate(
        [single_row],
        headers=["N", "OK", "P50(ms)", "P95(ms)", "P99(ms)", "Mean(ms)", "Max(ms)", "Fail"],
        tablefmt="github",
    )
    # Table 2: 并发吞吐
    rows2 = []
    for c in concurrency_results:
        rows2.append(
            [
                c.concurrency,
                c.total_requests,
                c.successful,
                c.failed,
                f"{c.wall_time_s:.2f}",
                f"{c.rps:.2f}",
                f"{c.p50_ms:.1f}",
                f"{c.p95_ms:.1f}",
                f"{c.p99_ms:.1f}",
                f"{c.max_ms:.1f}",
                c.completion_tokens_total,
            ]
        )
    t2 = tabulate(
        rows2,
        headers=[
            "Concurrency",
            "Total",
            "OK",
            "Fail",
            "Wall(s)",
            "RPS",
            "P50(ms)",
            "P95(ms)",
            "P99(ms)",
            "Max(ms)",
            "CompTokens",
        ],
        tablefmt="github",
    )
    # Table 3: 模型成本
    rows3 = []
    for c in cost_results:
        rows3.append(
            [
                c.model,
                c.vendor,
                c.prompt_tokens,
                c.completion_tokens,
                c.total_tokens,
                f"{c.latency_ms:.1f}",
                f"${c.prompt_price_per_1k:.5f}",
                f"${c.completion_price_per_1k:.5f}",
                f"${c.cost_usd:.6f}",
                "ok" if c.success else "skipped",
            ]
        )
    t3 = tabulate(
        rows3,
        headers=[
            "Model",
            "Vendor",
            "PromptTok",
            "CompTok",
            "TotalTok",
            "Latency(ms)",
            "$ Prompt/1K",
            "$ Comp/1K",
            "$ Cost",
            "Status",
        ],
        tablefmt="github",
    )
    return {"single": t1, "concurrency": t2, "cost": t3}


def _render_markdown(
    cfg: dict[str, Any],
    single_stats: dict[str, float],
    concurrency_results: list[ConcurrencyResult],
    cost_results: list[ModelCostResult],
    tables: dict[str, str],
    note: str = "",
) -> str:
    """生成 docs/BENCHMARK.md。"""
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines: list[str] = []
    lines.append("# LLM 性能基准报告")
    lines.append("")
    lines.append(f"- **生成时间**：{now}")
    lines.append(f"- **API Base**：`{cfg['api_base']}`")
    lines.append(f"- **默认模型**：`{cfg['default_model']}`")
    lines.append(f"- **压测 Prompt**：`{cfg['prompt']}`")
    lines.append(f"- **max_tokens**：{cfg['max_tokens']}")
    lines.append("- **测试工具**：`scripts/benchmark.py`（httpx + asyncio）")
    lines.append("")
    lines.append(
        "> 本报告由 `python scripts/benchmark.py` 实跑生成，所有数据均为真实 API 调用结果。"
    )
    if note:
        lines.append("")
        lines.append(f"> 注：{note}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. 单请求延迟（sequential）")
    lines.append("")
    lines.append("目的：测基线延迟分布，识别冷启动 / 预热 / 网络抖动。")
    lines.append("")
    lines.append("```")
    lines.append(tables["single"])
    lines.append("```")
    lines.append("")
    levels = cfg.get("concurrency_levels") or list(CONCURRENCY_LEVELS)
    lines.append("## 2. 并发吞吐（RPS & P99）")
    lines.append("")
    lines.append(
        f"压测档位：`{', '.join(str(c) for c in levels)}`（每档 {cfg['requests_per_level']} 请求）。"
    )
    lines.append("")
    lines.append("```")
    lines.append(tables["concurrency"])
    lines.append("```")
    lines.append("")
    lines.append("**怎么读这张表**：")
    lines.append("")
    lines.append(
        "- **RPS** = 成功请求数 / wall time。RPS 不一定随并发线性增长——上游 LLM 端点的限流、连接复用、序列化都会让曲线早早就开始变平。"
    )
    lines.append("- **P99 延迟** 是判断 SLA 的关键指标（最差 1% 用户的体验）。")
    lines.append(
        "- **Fail** 列非 0 时通常意味着触发了上游限流（429）或超时，需要回退并发或加重试。"
    )
    lines.append("")
    lines.append("## 3. 模型 Token 成本")
    lines.append("")
    lines.append(
        "目的：同一个 prompt 推到不同模型，看 prompt / completion token 数与单次 USD 成本。"
    )
    lines.append("")
    lines.append("```")
    lines.append(tables["cost"])
    lines.append("```")
    lines.append("")
    lines.append("**怎么读这张表**：")
    lines.append("")
    lines.append("- **Cost** 是基于厂商公开价（USD / 1K tokens）按本次实际 token 数计算。")
    lines.append("- 真实账单还需叠加：批量折扣、缓存命中（如 Anthropic prompt cache）、")
    lines.append("  失败重试的额外 token 消耗、并发限流导致的 `null` usage 情况。")
    lines.append("- `skipped` 行的模型表示 MODEL_PRICING 未配置单价或与本 base_url 无关，")
    lines.append("  跳过调用以避免误报。")
    lines.append("")
    lines.append("## 4. 复现方式")
    lines.append("")
    lines.append("```bash")
    lines.append("# 安装依赖（项目用 uv）")
    lines.append("uv pip install tabulate")
    lines.append("")
    lines.append("# 跑一轮：10 并发 × 5 请求 × 默认模型 deepseek-chat")
    lines.append(".venv/bin/python scripts/benchmark.py \\")
    lines.append("    --concurrency 10 --requests 5 --model deepseek-chat")
    lines.append("")
    lines.append("# 自定义压测规模")
    lines.append(".venv/bin/python scripts/benchmark.py \\")
    lines.append("    --concurrency 50 --requests 30 --model deepseek-chat \\")
    lines.append('    --prompt "请解释 Transformer 的 self-attention"')
    lines.append("```")
    lines.append("")
    lines.append("产物：")
    lines.append("")
    lines.append("- 控制台表格（上方）")
    lines.append("- `scripts/benchmark_results.json`（结构化结果，便于 CI 对比）")
    lines.append("- `docs/BENCHMARK.md`（本文件）")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 5. 工程化要点（写在简历上）")
    lines.append("")
    lines.append("1. **真实压测，不 mock**：所有数据来自上游 LLM 端点，能反映实际限流与抖动。")
    lines.append("2. **百分位延迟**：用 `statistics.quantiles` 算 P50 / P95 / P99，")
    lines.append("   比 mean 更有 SLA 价值。")
    lines.append("3. **成本量化**：把 token 单价表内置到脚本里，")
    lines.append("   每次跑完自动出 USD 成本，省得手工算。")
    lines.append(
        "4. **可复现**：单一 CLI 入参（`--concurrency` / `--requests` / `--model` / `--prompt`），"
    )
    lines.append("   输出 JSON + Markdown 双格式，便于 Git diff 与 CI artifact。")
    lines.append("5. **失败可观测**：错误样本会留在 JSON 里（`errors_sample`），")
    lines.append("   触发限流时能立即看到上游返回。")
    return "\n".join(lines) + "\n"


# ---------- 主流程 ----------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="LLM 性能基准测试：延迟分位 / 并发 RPS / token 成本。",
    )
    p.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help=(
            "场景 2 用的并发档位。提供单个数字则只跑这一档（如 10）；不传则跑标准三档 10/50/100。"
        ),
    )
    p.add_argument(
        "--requests",
        "--n",
        dest="requests",
        type=int,
        default=5,
        help="场景 1（sequential）单档请求数 + 场景 2 每档并发下的请求数",
    )
    p.add_argument(
        "--model",
        default="deepseek-chat",
        help="压测主模型（场景 1/2 使用此模型）；默认 deepseek-chat",
    )
    p.add_argument(
        "--prompt",
        default=DEFAULT_PROMPT,
        help="压测 prompt",
    )
    p.add_argument(
        "--scenarios",
        default="all",
        help="运行哪些场景：all | single,concurrency,cost（逗号分隔）",
    )
    p.add_argument(
        "--cost-models",
        default="deepseek-chat,deepseek-reasoner,gpt-4o-mini,gpt-4o",
        help="场景 3 跑的模型列表（逗号分隔）",
    )
    p.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "scripts"),
        help="JSON 结果输出目录",
    )
    p.add_argument(
        "--report",
        default=str(PROJECT_ROOT / "docs" / "BENCHMARK.md"),
        help="Markdown 报告输出路径",
    )
    return p.parse_args()


def _scenarios_to_run(spec: str) -> set[str]:
    spec = spec.strip().lower()
    if spec == "all":
        return {"single", "concurrency", "cost"}
    return {s.strip() for s in spec.split(",") if s.strip()}


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    env = _load_env()
    api_key: str = env["api_key"]
    api_base: str = env["api_base"]
    default_model: str = env["default_model"]

    # CLI --model 优先于 .env 默认
    model = args.model or default_model
    prompt = args.prompt
    n = args.requests

    scenarios = _scenarios_to_run(args.scenarios)
    # --concurrency 提供单档（覆盖默认三档 10/50/100）；不提供则跑三档
    concurrency_levels: tuple[int, ...] = (
        (max(1, args.concurrency),) if args.concurrency else CONCURRENCY_LEVELS
    )
    requests_per_level = max(1, args.requests)

    # httpx client：连接池放大一些以应对高并发
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
    timeout = httpx.Timeout(REQUEST_TIMEOUT_S, connect=30.0)

    cfg_snapshot = {
        "api_base": api_base,
        "default_model": default_model,
        "model": model,
        "prompt": prompt,
        "max_tokens": MAX_TOKENS,
        "concurrency_levels": list(concurrency_levels),
        "requests_per_level": requests_per_level,
        "scenarios": sorted(scenarios),
    }

    print(
        f"[config] api_base={api_base}  model={model}  "
        f"concurrency_levels={list(concurrency_levels)}  requests/level={n}"
    )
    print(f"[config] scenarios={sorted(scenarios)}  prompt={prompt!r}")
    print()

    single_results: list[SingleRequestResult] = []
    single_stats: dict[str, float] = {}
    concurrency_results: list[ConcurrencyResult] = []
    cost_results: list[ModelCostResult] = []

    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        if "single" in scenarios:
            print(f"[scenario 1/3] 单请求延迟：N={n}, model={model}")
            single_results, single_stats = await scenario_single_latency(
                client, api_base, api_key, model, prompt, n
            )
            print(
                f"  -> P50={single_stats['p50_ms']:.1f}ms  P95={single_stats['p95_ms']:.1f}ms"
                f"  P99={single_stats['p99_ms']:.1f}ms  fail={single_stats['failed']}"
            )
            print()

        if "concurrency" in scenarios:
            print(
                f"[scenario 2/3] 并发压测：levels={list(concurrency_levels)}, reqs/level={requests_per_level}"
            )
            for lvl in concurrency_levels:
                print(f"  - concurrency={lvl}  firing {requests_per_level} requests ...")
                cr = await scenario_concurrency(
                    client,
                    api_base,
                    api_key,
                    model,
                    prompt,
                    concurrency=lvl,
                    total_requests=requests_per_level,
                )
                concurrency_results.append(cr)
                print(
                    f"    ok={cr.successful}/{cr.total_requests}  RPS={cr.rps:.2f}"
                    f"  P99={cr.p99_ms:.1f}ms  fail={cr.failed}"
                )
            print()

        if "cost" in scenarios:
            models = [m.strip() for m in args.cost_models.split(",") if m.strip()]
            print(f"[scenario 3/3] 模型 token 成本：{models}")
            cost_results = await scenario_model_cost(
                client,
                api_base,
                api_key,
                api_base_default=api_base,
                api_key_default=api_key,
                models=models,
                prompt=prompt,
            )
            for c in cost_results:
                if c.success:
                    print(
                        f"  - {c.model:24s} prompt={c.prompt_tokens:4d} comp={c.completion_tokens:4d}"
                        f" cost=${c.cost_usd:.6f}  ({c.latency_ms:.0f}ms)"
                    )
                else:
                    print(f"  - {c.model:24s} {c.error}")
            print()

    # 渲染表格
    tables = _render_tables(single_stats, concurrency_results, cost_results)

    # 控制台输出
    print("=" * 78)
    print("单请求延迟（sequential）")
    print("=" * 78)
    print(tables["single"])
    print()
    print("=" * 78)
    print("并发吞吐")
    print("=" * 78)
    print(tables["concurrency"])
    print()
    print("=" * 78)
    print("模型 token 成本")
    print("=" * 78)
    print(tables["cost"])
    print()

    # JSON 输出
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "benchmark_results.json"
    payload: dict[str, Any] = {
        "config": cfg_snapshot,
        "scenarios": {
            "single_latency": {
                "stats": single_stats,
                "results": [asdict(r) for r in single_results],
            },
            "concurrency": {
                "results": [asdict(c) for c in concurrency_results],
            },
            "model_cost": {
                "results": [asdict(c) for c in cost_results],
            },
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[saved] {json_path}")

    # Markdown 报告
    md_path = Path(args.report)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_text = _render_markdown(
        cfg_snapshot, single_stats, concurrency_results, cost_results, tables
    )
    md_path.write_text(md_text, encoding="utf-8")
    print(f"[saved] {md_path}")

    return payload


def main() -> int:
    args = parse_args()
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
