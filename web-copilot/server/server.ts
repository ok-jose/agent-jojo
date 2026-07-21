/**
 * CopilotKit runtime server —— 把前端的 CopilotKit 协议请求代理到后端。
 *
 * 当前是 v0 搭壳，结构跑通即可；接真实后端的 OpenAI 兼容端点（/v1/chat/completions）
 * 走 @copilotkit/runtime OpenAIAdapter 这一行打开。
 *
 * 数据通路：
 *   前端 (5173) → vite proxy /api/copilotkit → 本服务 (4000)
 *   本服务 (4000) → 后端 OpenAI 兼容端点
 *
 * 后续工作（每个 v0.1 → 1.0 milestone）：
 *   - 接 LangGraph SDK（首选，因后端已有 orchestrator）
 *   - 接 useCopilotAction 把后端 citations 做成可视卡片（generative UI）
 *   - 流式响应（SSE → WebSocket）
 */

import { Hono } from "hono";
import { serve } from "@hono/node-server";
import { CopilotRuntime, OpenAIAdapter } from "@copilotkit/runtime";

const FASTAPI_BASE_URL =
  process.env.FASTAPI_BASE_URL ?? "http://localhost:8000";

// OpenAIAdapter 把 CopilotKit 协议打成 OpenAI ChatCompletion 格式，
// 打到 FASTAPI_BASE_URL/v1/chat/completions。
// 后端需要暴露一个 OpenAI 兼容端点（v1.1 milestone 计划）。
const serviceAdapter = new OpenAIAdapter({
  apiKey: process.env.FAKE_LLM_KEY ?? "sk-no-auth-needed",
  model: "agent-jojo",
  baseURL: `${FASTAPI_BASE_URL}/v1`,
  // 关闭 OpenAI 自带的 tool calls（v0 搭壳先直通对话）
  tools: [],
});

const copilotKit = new CopilotRuntime({
  // 预留：将来用 dangerouslyAllowUnsafeTools:false 强制所有 action 注册
});

const app = new Hono();

app.get("/healthz", (c) =>
  c.json({
    status: "ok",
    runtime: "copilotkit",
    upstream: `${FASTAPI_BASE_URL}/v1`,
    mode: "v0-scaffold",
  }),
);

/**
 * 入口：所有 CopilotKit 请求都进这里。
 * runtime 内部按请求方法 / content-type 路由到 GraphQL / REST 处理。
 */
app.all("/copilotkit/*", async (c) => {
  const req = c.req.raw;
  const res = await copilotKit.fetch(req, { serviceAdapter });
  return res as unknown as Response;
});

app.all("/copilotkit", async (c) => {
  const req = c.req.raw;
  const res = await copilotKit.fetch(req, { serviceAdapter });
  return res as unknown as Response;
});

const port = Number(process.env.RUNTIME_PORT ?? 4000);
console.log(`[copilotkit-runtime] listening on http://localhost:${port}`);
console.log(`[copilotkit-runtime] upstream=${FASTAPI_BASE_URL}/v1`);

serve({ fetch: app.fetch, port });
