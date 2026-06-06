# 动态 AI 模型路由方案设计

> 配套文档：[README.md](../README.md) · [ARCHITECTURE.md](./ARCHITECTURE.md) · [v1_health_check.md](./v1_health_check.md) · [BENCHMARK.md](./BENCHMARK.md) · [LESSONS_LEARNED.md](./LESSONS_LEARNED.md)

## 1. 业务问题

企业 AI Agent 平台要把"调用 LLM"这件事**治理好**：单一模型既不便宜（高 token 成本）也不稳（单点故障、限流），但 N 个模型又涉及路由选择、容错降级、限流协调这三件事。本方案要解决的核心 trade-off：

- **成本**：高质量模型（如 `deepseek-reasoner` / `LongCat-2.0-Preview`）贵，便宜模型（如 `deepseek-chat`）质量可能差
- **质量**：不是所有任务都需要顶级模型；闲聊/总结/分类用 Flash 级就够了
- **可用性**：单点故障导致整个平台瘫，必须有降级链路

> 简历原句："**根据任务类型自动匹配最优模型，兼顾质量、成本与可用性**"。当前实现是按 **优先级 + 加权随机**做的（不是真正的 task-aware 分类路由），**这点先讲清楚**——任务分类路由留给 v1.1。

## 2. 设计目标

**3 个不变量（必须满足）**：

1. **确定性优先**：`model_preference` 参数显式指定某个 model 时，必须 100% 路由到该 model（业务 override 优先）
2. **降级永不阻塞**：首选模型失败（网络/限流/熔断）必须沿候选顺序降级到下一个可达模型
3. **熔断隔离**：单模型连续失败不能拖累其他模型（隔离故障域）

**3 个可调参数（业务可配置）**：

1. `priority`：模型优先级，0 最高；同 priority 内才走加权随机
2. `weight`：同优先级内的权重系数（≥0.01），权重越大被选中概率越高
3. `failure_threshold` + `recovery_timeout`：熔断器阈值，详见 §5

## 3. 候选方案评估矩阵

| 方案 | 优点 | 缺点 | 适合场景 | 实际采用？ |
|---|---|---|---|---|
| **A. 优先级 + 同优先级内加权随机**（**当前实现**） | 简单、可解释、降级路径清晰 | 不感知任务类型；权重调优靠经验 | 多模型异构、需要确定性降级链路 | ✅ v1.0 |
| **B. 全加权随机（无优先级）** | 流量分布完全平滑 | 失败率高时全部模型同时遭殃 | 模型质量相近 | ❌ |
| **C. Round-Robin** | 实现最简单 | 不感知模型成本/质量差异 | 同质模型压测 | ❌ |
| **D. 任务分类路由** | 真正的 task-aware（如 SQL 任务用 deepseek-coder） | 需要前置意图识别或分类器 | 任务类型分布稳定、明确 | 🔜 v1.1+ |
| **E. Sticky session（按会话/用户绑定）** | 上下文连续性好 | 故障切换慢 | 强上下文场景 | ❌ 暂不考虑 |

## 4. 最终路由算法

实现见 `app/infrastructure/llm/model_router.py:77-98`：

```python
def _select_candidates(self, model_preference):
    # 1) 显式 preference 优先
    if model_preference:
        exact = [c for c in self._configs if c.model_id == model_preference]
        if exact:
            return exact

    # 2) 按 priority 分组
    by_prio: dict[int, list[ModelConfig]] = {}
    for cfg in self._configs:
        by_prio.setdefault(cfg.priority, []).append(cfg)

    # 3) 同优先级内按权重做加权随机
    ordered = []
    for prio in sorted(by_prio.keys()):
        group = by_prio[prio]
        # 加权随机分布：random.random() ** (1/weight) 让 weight 越大值越大
        scored = [(cfg, random.random() ** (1.0 / max(cfg.weight, 0.01)))
                  for cfg in group]
        scored.sort(key=lambda x: -x[1])
        ordered.extend(cfg for cfg, _ in scored)
    return ordered or list(self._configs)
```

**算法分解**：

| 步骤 | 行为 | 对应业务需求 |
|---|---|---|
| 1. 显式 preference | 用户/API 直接指定 model 时 100% 走指定 model | 业务 override（如指定"用 LongCat 处理代码任务"） |
| 2. 优先级分组 | 0 优先最高，按 priority 升序遍历 | 高优模型先尝试 |
| 3. 加权随机 | `random.random() ** (1/weight)` 让 weight 大的值更大 | 同优先级内按成本/质量偏好分流 |
| 4. 候选顺序输出 | 返回排序后的候选列表 | 后续 `chat()` 沿顺序尝试 |

**关键技巧**：`random.random() ** (1.0 / weight)` 是 **加权随机**的惯用写法——weight 越大，分数越高，被排到越前面。**注意代码里用了 `^`（不是 `**`）**：因为 mermaid lexer 误识别 `**` 为 stateDiagram PS token（见 LESSONS_LEARNED），代码注释与文档需要保持一致。

## 5. 熔断器 trade-off

`app/infrastructure/llm/circuit_breaker.py` 实现了三态熔断器：**CLOSED → OPEN → HALF_OPEN**。

**当前默认参数**：

| 参数 | 默认值 | 含义 | trade-off |
|---|---|---|---|
| `failure_threshold` | 5 | 连续失败 N 次后熔断打开 | 太小（3）→ 误熔（网络抖一下就跳闸）；太大（10）→ 故障检测慢 |
| `recovery_timeout` | 60s | OPEN 后等多久进入 HALF_OPEN | 太短（10s）→ 上游没恢复就重试浪费；太长（5min）→ 用户长时间不可用 |
| `half_open_max` | 1 | HALF_OPEN 最多放几次试探 | 多几次能多采样，但放大恢复期流量 |

**调参经验**（来自本项目实跑）：

- **不要追求 0 失败率**：把 `failure_threshold` 调小反而会在上游短暂 429 时把好模型误熔断
- **`recovery_timeout` ≥ 60s**：LLM 上游限流通常持续 30-60s，太短的恢复窗口等于没熔断
- **关键洞见**：熔断器是**单点故障隔离**工具，不是 SLA 工具——它保护"其他模型不被拖累"，不保护"用户一定能拿到结果"

**关键洞见**（关于 `**`）：在 mermaid 文档和代码注释里都要避免 `**` 字符——见 [LESSONS_LEARNED.md §3](./LESSONS_LEARNED.md)。

## 6. 降级顺序

`chat()` 沿 `_select_candidates` 返回的顺序逐个尝试：

```
[model_A(p=0, w=1.0), model_B(p=0, w=0.5), model_C(p=1, w=1.0)]
   ↓ 失败（RateLimitError / APIError / TimeoutError）
[model_B(p=0, w=0.5), model_C(p=1, w=1.0)]
   ↓ 失败 + 触发熔断
[model_C(p=1, w=1.0)]
   ↓ 失败
抛 RuntimeError("所有候选模型均不可用")
```

**tenacity 重试**（包裹单次模型调用）：
- `RateLimitError` / `APIError` / `asyncio.TimeoutError` → 触发重试
- 退避策略：1s → 2s → 4s，最多 3 次
- 重试 3 次都失败 → 切到下一个候选模型

**用户感知**：降级过程对调用方透明（最终只看到 `LLMResponse` 或 `RuntimeError`）。**如果候选都挂，平台会抛 `RuntimeError("所有候选模型均不可用")`**——这是 by design 的快速失败，业务侧可以在外层加 fallback 提示。

## 7. 实测数据

完整 benchmark 见 [BENCHMARK.md](./BENCHMARK.md)。**单模型（deepseek-chat，concurrency=10，5 请求）**：

| 指标 | 数值 | 含义 |
|---|---|---|
| P50 延迟 | 1751 ms | 中位响应时间 |
| P95 延迟 | 1919 ms | 95% 请求比这快 |
| P99 延迟 | 1929 ms | SLA 关键指标 |
| RPS | 2.66 | 受限于 5 个请求数（墙钟 ≈ 单次延迟） |
| 单次 token 成本 | $0.0001 | prompt 29 + completion 87 tokens |

**路由策略对成本的影响**（**估算**，不是实测）：

| 策略 | 预期 token 成本 | 延迟 | 质量 |
|---|---|---|---|
| 全走 deepseek-reasoner（128K 上下文 1M 模型） | $0.000296/次 | +30% | 最高 |
| 全走 deepseek-chat（Flash） | $0.000104/次 | 基线 | 良好 |
| 路由分流（70% Flash + 30% Pro） | ~$0.00016/次 | 接近基线 | 略高 |

> ⚠️ 上面是**估算**——当前 v1.0 benchmark 脚本只跑了 `deepseek-chat` 单模型，多模型分流 benchmark 是 v1.1 任务（见 §8）。

## 8. 优化方向

按优先级排：

1. **任务分类路由（v1.1）**：接 IntentRecognizer（树形分类器已有），把"代码任务 / 总结任务 / 闲聊任务"分流到不同模型。**这是简历原句"根据任务类型自动匹配最优模型"的真正落地**
2. **多模型成本对比 benchmark（v1.1）**：扩展 `scripts/benchmark.py`，跑 3 个模型 × 3 档并发，给出真实成本-质量矩阵
3. **路由可观测性（v1.1）**：每次 chat 在 `tracer.json` 里记录"选中了哪个 model / 降级了几次 / 触发熔断没"——配合 Tracer 已有抽象
4. **成本上限守卫（v1.2）**：单次对话累计 token 超过阈值时强制切到 Flash 模型（防止单次请求过贵）
5. **模型灰度发布（v2.0）**：新模型上线时按 5% 流量灰度，对比成功率/延迟再放量

---

**最后一句**：本设计是 **v1.0 学习版**——能跑、能讲清 trade-off、能被面试官问倒，但**还不算生产级**。生产级要加：自动调参（按真实 QPS 反馈）、多区域容灾、Prompt 缓存、模型版本管理。留给 v2.0。
