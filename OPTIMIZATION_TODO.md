# 优化 Todo 清单

## 高优先级

### 1. 添加完整测试体系

**背景**：当前项目零测试文件。

**要求**：

- 建立 `tests/` 目录，配置 `pytest + pytest-asyncio`
- **单元测试**：
  - ReAct 循环（`react_agent.py`）
  - Planner 计划执行（`planner.py`）
  - Reflection 质量审查（`reflection.py`）
  - RAG 检索 / 重排序 / 生成（`retriever.py` / `reranker.py` / `generator.py`）
  - 意图识别（`recognizer.py`）
  - 工具系统（`base.py` / `registry.py` / `router.py`）
  - 内存管理（`short_term.py` / `long_term.py` / `manager.py`）
  - 模型路由 / 熔断器（`model_router.py` / `circuit_breaker.py`）
- **集成测试**：Agent 编排完整流程（`orchestrator.py`）
- **API 测试**：chat、document、health 端点
- 使用 mock/patch 隔离外部依赖（LLM、Redis、Milvus、DB）

---

### 2. 将 RAG 系统接入 chat API 路由  ✅ DONE (v1.1, commit 7c21bc0)

**背景**：RAG（retriever / reranker / generator）已完整实现，但没有任何 API 路由调用，属于死代码。

**要求**：

- 在 chat 路由中，当意图识别为问答/文档类时优先走 RAG 检索
- 将检索结果作为 evidence 传给 Reflection Agent
- API 响应中返回引用信息（citations）
- 支持环境变量控制是否启用 RAG

---

### 3. 修复文档上传后不写入向量库  ✅ DONE (v1.1, commit cdf9dc3)

**背景**：文档上传路由（`document.py`）只将文档存入 DB（Document + DocumentChunk），没有生成 embedding 写入 Milvus，导致 RAG 检索无法使用上传的数据。

**要求**：

- 上传成功后对每个 chunk 生成 embedding 并写入 Milvus
- 记录 vector_id 到 DocumentChunk 以便追溯
- 处理向量写入失败的情况（异步重试或失败状态标记）

---

## 中优先级

### 4. 添加认证/鉴权中间件

- JWT 或 API Key 鉴权
- 保护所有 API 端点

### 5. 添加速率限制中间件

- 防止 LLM 调用被滥用
- 可按用户/IP 限流

### 6. ModelRouter 单例化

- 当前 `chat.py` 的 `_build_router()` 每次请求新建实例
- 改为应用启动时创建，请求复用

---

## 低优先级

### 7. 意图识别增强

- 当前纯关键词匹配，可扩展性差
- 可考虑接入轻量 ML 分类器或 LLM 辅助判断

### 8. 替换 `datetime.utcnow`

- Python 3.12+ 已废弃，改用 `datetime.now(timezone.utc)`

### 9. 完善 OpenAPI 文档

- 添加 tags、descriptions、security schemes
