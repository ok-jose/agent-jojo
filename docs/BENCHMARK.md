# LLM 性能基准报告

- **生成时间**：2026-06-05 10:41:25 UTC
- **API Base**：`https://api.deepseek.com/v1`
- **默认模型**：`deepseek-chat`
- **压测 Prompt**：`请用两句话解释「AI Agent 多模型路由」的核心思想，并指明它解决的最关键问题是什么。`
- **max_tokens**：128
- **测试工具**：`scripts/benchmark.py`（httpx + asyncio）

> 本报告由 `python scripts/benchmark.py` 实跑生成，所有数据均为真实 API 调用结果。

---

## 1. 单请求延迟（sequential）

目的：测基线延迟分布，识别冷启动 / 预热 / 网络抖动。

```
|   N |   OK |   P50(ms) |   P95(ms) |   P99(ms) |   Mean(ms) |   Max(ms) |   Fail |
|-----|------|-----------|-----------|-----------|------------|-----------|--------|
|   5 |    5 |    1751.1 |    1919.1 |    1929.5 |     1735.9 |    1888.9 |      0 |
```

## 2. 并发吞吐（RPS & P99）

压测档位：`10`（每档 5 请求）。

```
|   Concurrency |   Total |   OK |   Fail |   Wall(s) |   RPS |   P50(ms) |   P95(ms) |   P99(ms) |   Max(ms) |   CompTokens |
|---------------|---------|------|--------|-----------|-------|-----------|-----------|-----------|-----------|--------------|
|            10 |       5 |    5 |      0 |      1.88 |  2.66 |    1583.7 |    2039.3 |    2094.8 |    1877.3 |          440 |
```

**怎么读这张表**：

- **RPS** = 成功请求数 / wall time。RPS 不一定随并发线性增长——上游 LLM 端点的限流、连接复用、序列化都会让曲线早早就开始变平。
- **P99 延迟** 是判断 SLA 的关键指标（最差 1% 用户的体验）。
- **Fail** 列非 0 时通常意味着触发了上游限流（429）或超时，需要回退并发或加重试。

## 3. 模型 Token 成本

目的：同一个 prompt 推到不同模型，看 prompt / completion token 数与单次 USD 成本。

```
| Model         | Vendor   |   PromptTok |   CompTok |   TotalTok |   Latency(ms) | $ Prompt/1K   | $ Comp/1K   | $ Cost    | Status   |
|---------------|----------|-------------|-----------|------------|---------------|---------------|-------------|-----------|----------|
| deepseek-chat | DeepSeek |          29 |        87 |        116 |          1511 | $0.00027      | $0.00110    | $0.000104 | ok       |
```

**怎么读这张表**：

- **Cost** 是基于厂商公开价（USD / 1K tokens）按本次实际 token 数计算。
- 真实账单还需叠加：批量折扣、缓存命中（如 Anthropic prompt cache）、
  失败重试的额外 token 消耗、并发限流导致的 `null` usage 情况。
- `skipped` 行的模型表示 MODEL_PRICING 未配置单价或与本 base_url 无关，
  跳过调用以避免误报。

## 4. 复现方式

```bash
# 安装依赖（项目用 uv）
uv pip install tabulate

# 跑一轮：10 并发 × 5 请求 × 默认模型 deepseek-chat
.venv/bin/python scripts/benchmark.py \
    --concurrency 10 --requests 5 --model deepseek-chat

# 自定义压测规模
.venv/bin/python scripts/benchmark.py \
    --concurrency 50 --requests 30 --model deepseek-chat \
    --prompt "请解释 Transformer 的 self-attention"
```

产物：

- 控制台表格（上方）
- `scripts/benchmark_results.json`（结构化结果，便于 CI 对比）
- `docs/BENCHMARK.md`（本文件）

---

## 5. 工程化要点（写在简历上）

1. **真实压测，不 mock**：所有数据来自上游 LLM 端点，能反映实际限流与抖动。
2. **百分位延迟**：用 `statistics.quantiles` 算 P50 / P95 / P99，
   比 mean 更有 SLA 价值。
3. **成本量化**：把 token 单价表内置到脚本里，
   每次跑完自动出 USD 成本，省得手工算。
4. **可复现**：单一 CLI 入参（`--concurrency` / `--requests` / `--model` / `--prompt`），
   输出 JSON + Markdown 双格式，便于 Git diff 与 CI artifact。
5. **失败可观测**：错误样本会留在 JSON 里（`errors_sample`），
   触发限流时能立即看到上游返回。
