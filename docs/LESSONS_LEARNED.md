# LESSONS_LEARNED — LLM 集成六大坑

> 记录 agent-jojo 在 LLM 路由层联调中实际踩过的 6 类问题，按"现象 / 根因 / 排查路径 / 教训 / 防御"五段式组织，文末附通用 SOP。版本：2026-06-05 session 实测。

---

## 坑 1：平台账户额度机制 —— key ≠ 账户

**现象**
切到 longcat 平台后，无论换 key 还是换模型（`LongCat-2.0-Preview` / `LongCat-Flash-Chat`）都返回 `429`。控制台账户页却显示"今日剩余 4,999,979 tokens"。

**根因**
LongCat 对 `LongCat-2.0-Preview` 设有每日 5M tokens 公共额度。账户页"剩余额度"是按账户聚合的，但单个 key 可能绑在某个**子账户**下，子账户额度独立计数 —— 看似有效、看似有余，但打到具体子账户时已被别处跑光。

**排查路径**
1. 控制台"账户用量" → 切到**子账户维度**查看
2. 重新生成 key → 检查弹窗提示的归属账户
3. 独立 `curl` 脚本绕过客户端，验证 `429` 是平台返回而非 SDK 误报

**教训**
**key ≠ 账户 ≠ 子账户**。遇到 429 第一反应不应该是"换 key"，而是"查用量页"。

**防御**
- 平台接入清单记录"额度粒度"（账户 / 子账户 / 项目 / 模型）
- 多 key 轮询：每个 key 绑不同子账户

---

## 坑 2：同平台多套餐 key 类型不通用（minimax 案例）

**现象**
用 minimax 控制台 "API Keys" 页创建的 key 调 Token Plan 模型，返回 `401`，错误码 `1004`。

**根因**
minimax 控制台有 **3 套独立 key 体系**：TokenPlan Key / API Key / Coding Plan Key（`sk-cp-` 前缀）。三套互不通用 —— A 套餐 key 调 B 套餐资源直接 `1004`。

**排查路径**
1. 控制台顶部 tab 确认 key 是从哪个套餐页签创建的
2. 错误码 `1004` → 文档检索 → 定位"key 与套餐不匹配"
3. 创建 key 时**红字提示**会写明归属套餐，逐字读

**教训**
**key 的"出生地"决定了它能调什么**。同平台多套餐接入必须为每个套餐单独管理 key 池。

**防御**
- `.env` 按套餐分文件：`env.tokenplan` / `env.codingplan` / `env.api`
- 申请 key 时记录 `前缀 + 套餐 + 创建时间` 三元组

---

## 坑 3：协议栈硬限制 —— Coding Plan 不支持 OpenAI 兼容

**现象**
minimax Coding Plan（`sk-cp-`） + OpenAI SDK + `base_url=https://api.minimaxi.com/v1` → 永远 `401`，换 base_url / model 都无效。

**根因**
Coding Plan 是**协议受限**套餐，官方只支持 Anthropic Messages 协议 和 minimax 自研协议（`/anthropic` 或 `/text/chatcompletion_v2`）。**不暴露** OpenAI 兼容端点，OpenAI SDK 的请求根本到不了 Coding Plan 资源池。

**排查路径**
1. 翻官方文档 → "Coding Plan 接入指南" → 明确列出支持协议
2. 试错 `/v1` → 试错 `/anthropic` → 命中 → 确认协议栈
3. 切换 SDK：OpenAI SDK → Anthropic SDK 或 minimax 自研 SDK

**教训**
**第三方平台协议支持矩阵要查文档**。OpenAI 兼容 ≠ Anthropic 兼容 ≠ 自研协议。

**防御**
- 接入新套餐前先看"协议支持矩阵"再写代码
- 配置层加 `protocol: openai | anthropic | native` 字段，路由按协议选 SDK

---

## 坑 4：pydantic-settings 环境变量优先级 —— shell env 覆盖 .env

**现象**
`.env` 改了 N 次，每次启动应用依然用老的 key，401 不断。

**根因**
pydantic-settings 加载顺序：**shell 环境变量 > .env 文件**。当天早些时候 export 过一个 OpenAI 官方 key（`sk-proj-...`）到 shell，残留值优先级高于 .env，怎么改文件都没用。

**排查路径**
```bash
env | grep -i openai                              # 1. 看 shell 有没有残留
ps eww <pid> | tr ' ' '\n' | grep -i openai       # 2. 看进程实际拿到的 env
unset OPENAI_API_KEY                              # 3. 临时清掉
# 4. 永久修复：编辑 ~/.zshrc 删除 export 行
```

**教训**
**shell 残留 env 是 LLM 集成的"幽灵 bug"**。本地换 key 必须同时清 shell。

**防御**
- `.env` 改动后跑 `env | grep <KEY_NAME>` 验证
- 用 `direnv` 或 `uv run` 隔离项目环境
- 启动日志首行打印"当前 key 前 8 位 + base_url"

---

## 坑 5：OpenAI 官方 key 格式混淆 —— 前缀可作平台线索

**现象**
多家平台 key 长得像：`sk-proj-...`（OpenAI 官方）/ `sk-...`（OpenAI 老格式 / 多数兼容平台）/ `sk-cp-...`（minimax Coding Plan）。混用必然 401。

**根因**
**key 前缀不是装饰，是平台/套餐指纹**。OpenAI 官方 2024 年后切换到 `sk-proj-` 项目级 key，老格式 `sk-` 仍在用；第三方平台通常自定义前缀防错位。

**排查路径**
1. `cat .env` 取出当前 key 实际值
2. 取前 8 位前缀对照：`sk-proj-` / `sk-` / `sk-cp-` / 其它
3. 查"key 前缀 → 平台"速查表
4. 不匹配则去正确平台重新申请

**教训**
**key 格式是平台识别的辅助手段**。申请时记前缀，401 排查省一半时间。

**防御**
- 维护 `key 前缀 → 平台/套餐` 速查表
- 加载时打印"key 前 8 位"，对不上预期前缀直接报错

---

## 坑 6：跨平台 key / base_url / model 三元组错位

**现象**
组合 A 平台 key + B 平台 base_url + C 平台 model，404 / 401 / 模型不存在 三连。

**根因**
**`api_key` / `base_url` / `model` 三者必须同源**。三者来自不同文档、复制粘贴是 LLM 网关初期最高频错误。

**排查路径**
1. 三个值贴一起肉眼比对
2. `curl -H "Authorization: Bearer $KEY" $BASE_URL/models` 验 base_url
3. `base_url + model` 在平台官方 model 列表里查存在性

**教训**
**三元组一致性是 LLM 路由的不变量**。配置按平台维度组织，不要混在一份 `.env` 里。

**防御**
- `.env.template` 按平台分块：`# --- longcat ---` / `# --- minimax tokenplan ---` / `# --- minimax coding plan ---`
- 路由层在拼装请求前做"三元组来源校验"，不一致直接抛 `ConfigError`

---

## 通用排查 SOP（按本次实际顺序）

1. **看错误码**
   - `401` → 第 2 步（认证）
   - `429` → 第 3 步（额度）
   - `404` → 第 4 步（路由）
   - `400 invalid model` → 第 5 步（协议 / 套餐）

2. **401 认证三连查**
   - `env | grep <KEY_NAME>` → shell 有没有残留？
   - `cat .env` → 文件值对不对？
   - key 前 8 位 → 是不是这个平台的 key？
   - 控制台 → key 过期没 / 套餐对不对？

3. **429 额度两查**
   - 平台"账户用量" → 切到子账户 / 项目维度
   - 平台文档 → 该模型是否限流 + 刷新周期

4. **404 路由三查**
   - `base_url` 是不是平台官方地址？
   - `model` 名在平台列表里有没有？
   - 协议路径（`/v1` / `/anthropic`）平台支不支持？

5. **协议 / 套餐不匹配**
   - 翻官方"接入指南" → 确认 SDK / 协议 / 套餐对应
   - 必要时切换 SDK（OpenAI ↔ Anthropic ↔ 自研）

6. **最后手段**：独立 `curl` 脚本绕过所有客户端，验证平台本身通不通。

---

# LESSONS_LEARNED — RAG 端到端联调 5 大坑

> agent-jojo v1.0 RAG 链路（FastAPI + ollama bge-m3 + Milvus 2.4 + CrossEncoder rerank + qwen2.5:3b 生成）真实串通后追加。坑主要在"集成层"——单组件都通，连起来就炸。版本：2026-06-06 session 实测。

---

## 坑 7：SQLAlchemy 异步 + 同步 driver 桥接 —— `greenlet` 缺包

**现象**
首次跑 RAG 链路，直接报 `ValueError: the greenlet library is required to use this function. No module named 'greenlet'`。

**根因**
项目用 `psycopg2-binary`（**同步 driver**）+ SQLAlchemy 异步引擎。SQLAlchemy async 调用同步 driver 时需要 `greenlet` 库做协程桥接，但 **`greenlet` 不会作为 `sqlalchemy` 的传递依赖被装上**——SQLAlchemy 2.0 设计上假设异步用 `psycopg[binary,pool]`（psycopg 3）做 driver，那种组合自带 async 不需要 greenlet。

**排查路径**
```bash
# 1. 确认错误确实是 greenlet 缺失
.venv/bin/python -c "import greenlet"  # ModuleNotFoundError
# 2. 装上
uv pip install greenlet
# 3. 同步到 lock 文件（防止下次 uv sync 又被干掉）
uv add greenlet
```

**教训**
**用了非标组合（async engine + 同步 driver）必须显式列依赖**，别相信 SQLAlchemy 传递依赖会兜底。

**防御**
- `pyproject.toml` 把 `greenlet>=3.0.0` 显式列入 `[project].dependencies`
- v1.1 议题：迁移到 `psycopg[binary,pool]>=3.1`（psycopg 3 async driver，URL 改 `postgresql+psycopg://...`），从根上消除 greenlet 需求
- 启动时跑一次 `engine.connect()` 探活，提前暴露 greenlet 缺失

---

## 坑 8：FastAPI `app.state` 字段命名不一致 —— RAG 组件"未就绪"假象

**现象**
上传文档时日志告警 `RAG 组件未就绪，chunk 仅写 PG，不进 Milvus`——但 `main.py` lifespan 里明明初始化了 `app.state.milvus` 和 `app.state.embedding`。

**根因**
路由代码读 `request.app.state.rag_milvus_collection`，但 lifespan 里只塞了 `app.state.milvus`，**从来没设过 `rag_milvus_collection` 字段**。`getattr(state, "rag_milvus_collection", None)` 永远返回 None → 整个 if 守卫 False → 走到 else 路径。

**排查路径**
1. 看日志关键词 "未就绪" → 定位 `upload_document` 第 118 行
2. 比对 `lifespan` 设了哪些 state 字段 vs 路由读了哪些
3. 用 `dir(request.app.state)` 在路由里 dump 出来对比

**教训**
**FastAPI 跨函数状态传递 = "lifespan 写 N 个字段 + 路由读 N 个字段" 双向契约**。任意一端字段名拼错 / 漏设，组件就"假性未就绪"。

**防御**
- 把 RAG 组件塞 state 的代码抽成 `_init_rag_components(app, settings)` 单一函数，路由侧用 `getattr(state, "rag_components", {})` 一次拿整个 dict
- 启动后跑一次 `_sanity_check_components(state)`：缺关键字段直接抛错
- lifespan 日志加 "已注入 state 字段: [embedding, milvus, retriever, ...]" 一行清晰可见

---

## 坑 9：Pydantic 静默忽略未知字段 —— 客户端开关失灵

**现象**
Web UI 勾上 "RAG 知识库问答" toggle 后，**永远走 fallback 普通对话**，但 curl 直接打 `/api/v1/chat` 传 `use_rag: true` 反而能命中。

**根因**
`ChatRequest` schema 里**根本没定义 `use_rag` 字段**。前端发 `{"messages": [...], "use_rag": true}` 时，Pydantic 默认 `extra="ignore"`，`use_rag` 被**静默丢弃**——不报错、也不警告。路由拿到 `payload.use_rag` 属性 → Pydantic 默认值 `False` → 永远 fallback。

**排查路径**
```python
# 1. 序列化 schema 看实际字段
python -c "from app.models.schemas import ChatRequest; print(ChatRequest.model_json_schema())"
# 2. 跟前端发的 payload 对比
# 3. 在路由加 print(payload.model_dump()) 验证接收到的值
```

**教训**
**Pydantic 静默 ignore 是"分布式系统最阴险的失败模式"**——客户端以为请求正确，服务端收不到，业务逻辑悄无声息走错路径。前后端字段对齐必须 schema 层面验证。

**防御**
- 关键业务字段（`use_rag` / `use_stream` / `enable_citation`）在 schema 里显式定义，**不要靠"前端发了后端就收到"**
- Pydantic 模型加 `model_config = ConfigDict(extra="forbid")` 在 dev 环境**显式拒绝未知字段**，错误立刻暴露
- 写 OpenAPI schema 文档，前端按 schema 生成 TS 类型（不能人工复制）

---

## 坑 10：组件协议不匹配 + 向量库 schema 缺业务字段 —— RAG 召回空 chunk

**现象**
日志 `MilvusManager.search() missing 2 required positional arguments: 'collection' and 'query_vector'`——retriever 调的是 pymilvus `Collection` 的原生协议，但 lifespan 传的是 `MilvusManager` 包装类。两个协议不兼容。

**排查路径**
1. 看错误信息 → 知道是 `MilvusManager.search` 签名问题
2. 看 `MilvusManager.search` 实际签名：`(collection, query_vector, top_k, **params)`
3. 看 `MultiRetriever._search_milvus` 调的方式：`coll.search(data=[vector], anns_field=..., param=..., limit=...)`——这是 pymilvus `Collection.search` 的协议
4. **再翻一层**：retriever 调 `output_fields=[text_field, id_field]`，但 Milvus 集合 schema 当时**只有 `id + embedding` 两个字段**，`text` 字段从来没建过
5. 即便 retriever 调通，也只能拿到 id，**召回内容是空的**

**根因（两层）**
1. **协议不匹配**：`MultiRetriever` 期望 raw pymilvus Collection 接口（按 docstring 设计），但 lifespan 传了 `MilvusManager` 包装
2. **schema 缺字段**：`MilvusManager.create_collection` 建表时只定义了 `id + embedding` 两个字段，`text/document_id/chunk_index` **一个都没建**——后续 insert 也只插了 2 列，metadata 里的 text/doc_id 全部被丢

**教训**
**RAG 集成是"组件协议对齐 + 数据落盘完整性"双重契约**。集成多个抽象层时：
- 协议对齐：lifespan 传给 retriever 的对象必须满足 retriever 期望的接口（不是最方便的接口）
- 数据落盘：往向量库写元数据时，**schema 必须先定义业务字段**，否则 metadata 静默丢失，召回回 0 内容

**防御**
- `MultiRetriever` 适配 `MilvusManager` 接口（async + dict 列表返回），而不是要 raw Collection——`lifespan` 不用关心底层细节
- `MilvusManager.create_collection` 一次性定义完整业务字段：`id + text + document_id + chunk_index + embedding`，**禁只定义向量字段**
- insert 接口签名严格 `insert(collection, vectors, metadata: list[dict])`，metadata 字段一一映射到 schema
- 集成测试：上传 1 个文档 → 直接查 Milvus 集合 → 断言 `output_fields=["text"]` 能拿到非空内容

---

## 坑 11：L2 distance 阈值方向性 bug —— 误杀相关召回

**现象**
"agent-jojo 用的什么 embedding 模型？"明明跟知识库相关，**RAG 路径还是 fallback**。日志：`RAG 召回最高分 0.964 < 阈值 1.2`。

**根因**
Milvus 集合用 **`metric_type="L2"`（欧氏距离，越小越相关）**。但 `rag_min_score` 默认阈值 `0.3` 是按"内积 IP（越大越相关）"假设设的——**阈值方向反了**。bge-m3 1024 维未归一化向量的相关文本 L2 distance 典型范围是 0.9~1.2，**几乎不会 < 0.3**，所以相关 query 全部被误判"未命中"。

**排查路径**
1. 跑 `retriever.retrieve(query, top_k=5, mode="vector")` 直接看 score 分布
2. 对比 query 相关性 vs score 大小——发现相关文档 score 反而更大
3. 看 `milvus_client.create_collection` 里 `metric_type="L2"`，确认 L2 distance（越小越好）
4. 调阈值到 `0.95`（落在 bge-m3 1024 维典型相关范围）→ RAG 命中

**教训**
**向量检索的"分数语义"由 metric 决定**：
- `L2`：越小越相关，阈值应当是上界
- `IP`（内积）：越大越相关，阈值是下界
- `Cosine`：越大越相关，阈值是下界
混用 metric 时**必须配套调阈值方向**，不能拿"通用阈值 0.3"硬套。

**防御**
- 选 metric 时在 schema 注释里写明"阈值方向"
- 启动时 dump 10 条样例 query → 人工/脚本看 score 分布 → 自动建议阈值范围
- v1.1 议题：把 metric 改成 `IP` + 归一化 bge-m3 向量（`normalize=True`）→ 用 cos 相似度，0~1 范围内阈值更可读

---

## RAG 端到端集成 SOP（按本次实际顺序）

1. **环境探活**（启动 FastAPI 前 30 秒）
   - Postgres / Milvus / ollama 三个进程都活着？端口都通？
   - `curl http://localhost:11434/api/tags` 验证 ollama
   - `python -c "import greenlet; print(greenlet.__version__)"` 验证同步 driver 桥接

2. **schema 先行**（建库前 5 分钟）
   - Milvus 集合 schema **一次性定义完整业务字段**：`id + 业务字段(text/document_id/chunk_index/...) + embedding`
   - 别只建 `id + embedding`，等业务字段需要时再加——schema 锁定后只能 drop + recreate

3. **组件协议对齐**（lifespan 启动时）
   - 看路由调 `request.app.state.<X>` 期望什么 → lifespan 显式塞同名字段
   - 启动日志打印"已注入 state 字段"清单，跟路由读的对一遍

4. **数据落盘完整性**（上传后 1 分钟验证）
   - 上传 1 个文档 → 直接查 Milvus 集合：`output_fields=["text"]` → 拿到非空内容
   - 不要相信"insert 返 success"就完事——`output_fields` 拿不到内容 = 静默丢字段

5. **Pydantic 字段对齐**（前后端联调时）
   - 关键业务字段（开关类）必须 schema 显式定义
   - dev 环境用 `extra="forbid"` 强制暴露未知字段

6. **阈值调优**（首次跑通后 5 分钟）
   - 跑 5~10 条样例 query → 打印 `top score` 分布 → 选阈值
   - 文档化 metric 类型 + 阈值方向 + 典型范围

7. **回退安全网**（生产前必做）
   - 任何 RAG 组件 init 失败 → chat 路由降级到普通 LLM（**不阻断用户**）
   - Milvus 召回失败 → 返回空结果 → 走 fallback（**不抛 500**）
   - 检索超时（>5s）→ 中止 RAG 路径 → 走普通 LLM 兜底
