# agent-jojo Copilot (web-copilot)

> 用 [CopilotKit](https://copilotkit.ai) 接通 agent-jojo FastAPI 后端，
> 给项目加一个 React/TypeScript 的 in-app 副驾驶前端子模块。

## 状态：v0 搭壳

- ✅ Vite + React + TypeScript 工程
- ✅ CopilotKit Chat UI 接入
- ✅ Hono runtime server 结构跑通
- ✅ vite proxy 多端点分流（/api/* 正确转发 :8000 与 :4000）
- ✅ FastAPI /v1/chat/completions OpenAI 兼容端点（后端）
- ⚠️ `openai` 是 CopilotKit OpenAIAdapter 的占位 dep —— ESM 顶层
  `import "openai"` 必须有包存在；我们不走真 OpenAI SDK
- ⏳ LangGraph native 接入（v1.0 milestone，代替 OpenAI 通用接口）
- ⏳ Generative UI（`useCopilotAction` 渲染 citations）
- ⏳ 流式响应 / WebSocket

注：当前 `pnpm install` 在沙箱内因 DNS 被锁无法执行；本机跑 `pnpm install` 后会生成 `pnpm-lock.yaml`。

## 架构

```
┌──────────────────────────────────────────────────────┐
│  Vite dev :5173                                      │
│  React + CopilotKit（前端 UI）                          │
└──────────────────────────────────────────────────────┘
         │              │              │
   /api/chat    /api/documents   /api/copilotkit
         │              │              │
         ▼              ▼              ▼
┌──────────────────────────────────────────────────────┐
│  FastAPI :8000                                       │
│   /chat        /documents     /copilotkit/info       │
│   /health      /traces                               │
└──────────────────────────────────────────────────────┘
                            ▲
                            │  OpenAIChatCompletion 协议
                            │
┌──────────────────────────────────────────────────────┐
│  CopilotKit runtime server :4000  (server/server.ts) │
│   - CopilotRuntime + OpenAIAdapter                   │
│   - 由 vite proxy /api/copilotkit/* → :4000          │
└──────────────────────────────────────────────────────┘
```

## 跑法

### 方式一：本地开发（推荐）

```bash
# 0) 你得先有 backend（agent-jojo FastAPI）开着 :8000
cd ..
.venv/bin/uvicorn app.main:app --reload --port 8000

# 1) 装 node 依赖（你本机跑；pnpm 锁文件会写出来）
cd web-copilot
pnpm install

# 2) 并行启 vite + runtime server
pnpm dev:full
#   vite:       http://localhost:5173
#   runtime:    http://localhost:4000/healthz  (CopilotKit 入口在 /copilotkit)
```

打开 `http://localhost:5173` 应该看到聊天界面。

### 方式二：Docker Compose（项目根目录一键起）

```bash
# 在项目根目录执行
docker compose up -d --build
```

web-copilot 会随 `app` 一起启动，访问 `http://localhost:5173`。
- `VITE_API_TARGET=http://app:8000` 让 vite proxy 指向容器内 backend
- `FASTAPI_BASE_URL=http://app:8000` 让 runtime server 指向容器内 backend

## 配置

通过环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `FASTAPI_BASE_URL` | `http://localhost:8000` | 后端 OpenAI 兼容服务地址 |
| `RUNTIME_PORT` | `4000` | CopilotKit runtime server 端口 |
| `FAKE_LLM_KEY` | `sk-no-auth-needed` | 占位 key（FastAPI 不强制鉴权时） |

## 跟主项目的契约

- **不修改** `app/main.py` / `pyproject.toml` / `.github/workflows/ci.yml`
- **不向** Python 测试 / lint 引入新依赖
- 自成一体的 TS 栈，pnpm + tsc + vite 各自检
- 主 Python CI 必须仍 181 passed，TS 工程可选（rustup/git-action 跑 pnpm install + tsc）

## 后续路线图（不在本 commit 范围）

| 优先级 | 任务 |
|---|---|
| P1 | FastAPI 加 `/v1/chat/completions` OpenAI 兼容端点（复用现有 `/chat` 逻辑） |
| P1 | LangGraph SDK native 接入 CopilotRuntime，启用前端 `agent="agent_jojo"` 多图切换 |
| P2 | `useCopilotAction` 把后端 citations 渲染为可点击 CitationCard |
| P2 | Streaming response：SSE → Agent step 实时显示 |
| P3 | Tailwind / shadcn 调整样式（脱离 react-quartz 直觉风格） |
