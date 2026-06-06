# AGENTS.md — agent-jojo 项目工作守则

> 给未来的 AI agent（OpenCode/Codex/Cursor/Aider 等）读的项目指南。
> 聚焦"项目特有事实 + 已被踩过的坑"，不写通用知识。

## 测试

### 测试栈
- pytest + pytest-asyncio，配置在 `pyproject.toml` 的 `[tool.pytest.ini_options]`：
  - `asyncio_mode = "auto"`（async 测试无需标 `@pytest.mark.asyncio`）
  - `testpaths = ["tests"]`
  - `addopts = "-v --tb=short"`
- `pytest-cov` 已加入 `[tool.uv].dev-dependencies`（>=5.0.0），CI 跑覆盖率时无需手动装

### 测试目录
- `tests/` 下放 `test_<module>.py`，每个文件对应一个目标模块
- 当前已有 4 个测试文件、共 72 个用例，全部 PASS，目标模块覆盖率 96-100%
- 覆盖率核心目标模块：recognizer 100% / schemas 100% / circuit_breaker 99% / model_router 96%

### 跑测命令
```bash
cd /Users/jose/work-studio/agent-jojo && .venv/bin/pytest tests/

# 加覆盖（pytest-cov 已在 dev-deps）
.venv/bin/pytest tests/ --cov=app --cov-report=term-missing

# 仅目标模块覆盖（旧命令也仍可用）
.venv/bin/pytest tests/ --cov=app.infrastructure.llm.circuit_breaker --cov=app.infrastructure.llm.model_router --cov=app.core.intent.recognizer --cov=app.models.schemas --cov-report=term-missing
```

### CI
- 配置在 `.github/workflows/ci.yml`（uv + Python 3.11 + ruff check + ruff format check + mypy app/ + pytest --cov + 可选 codecov）
- 触发：push / pull_request to main，同 PR 多次 push 取消旧 run
- 改 `pyproject.toml` dev-deps 后必须 `uv lock` 同步锁文件，否则 CI 装不到新包
- 项目-wide 覆盖 14%，目标模块（4 个）已 96-100%，不要因为整体 14% 把 CI 阈值卡太高

## 已踩过的代码坑（重要）

### `CircuitBreaker.__init__` 会夹 `recovery_timeout` 到 ≥ 0.1s
- 真实代码：`self.recovery_timeout = max(0.1, recovery_timeout)`
- 影响：写测试时如果传 `recovery_timeout=0.02` 实际是 0.1，sleep 必须 ≥ 0.1s 才能跨过恢复窗口
- 教训：测试熔断器"过恢复窗口"时，sleep 给 0.15~0.2s 别给 0.05s

### `ModelRouter._try_model` 内部封 tenacity 重试
- 重试的 `client.chat.completions.create` 调用在 `_try_model` 方法体里（`AsyncRetrying` 块）
- 想测重试行为必须 mock `router._clients[model_id].chat.completions.create`，不能整体替换 `router._try_model`（那样会把重试逻辑也绕过去）
- 想测多模型降级链路则反过来：保留 `_try_model`，让 stub 抛错／返回

### stub 替换的方法如果返回 Pydantic BaseModel，stub 必须返回同类型
- `LLMResponse` 是 BaseModel，不能用 `SimpleNamespace(...)` 凑合
- 用 `LLMResponse(content=..., model_id=...)` 构造最稳

### `IntentRecognizer` 的数字 regex 不支持负数
- 现有 `r"[-+]?\d*\.\d+|\d+"` 第二分支 `\d+` 不含符号
- 行为："-5 度" 会被切成 `["5"]`，负号丢
- 改造 regex 时要回退测试 `test_slots_regex_does_not_capture_sign_only`

## 项目硬性事实

- LLM 模型路由：`app/infrastructure/llm/model_router.py`（LLMResponse / ModelConfig / ModelRouter）
- 熔断器：`app/infrastructure/llm/circuit_breaker.py`（CircuitState 三态枚举）
- 意图识别：`app/core/intent/recognizer.py`（关键词规则版）
- API 模型：`app/models/schemas.py`（ChatRequest / ChatMessage / DocumentUpload 等）
- 配置：`app/config.py`（pydantic-settings，吃 .env）

## 项目简历作品定位（不写代码改动，但所有 PR 要呼应）
- "前端 + AI Agent 全栈" 实战学习项目；1 个月内从零搭建
- 卖工程化意识 + 横向扩展能力，不卖 LLM 深度
- 路线图 v1.0/v1.1/v2.0+ 在 README §9
- 架构图 6 张 Mermaid 在 docs/ARCHITECTURE.md
