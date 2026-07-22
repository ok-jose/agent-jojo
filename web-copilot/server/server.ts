/**
 * CopilotKit runtime server —— v2 协议适配层
 *
 * 数据通路：
 *   前端 (5173) → vite proxy /api/copilotkit → 本服务 (4000)
 *   本服务 → FastAPI /v1/chat/completions (8000) [OpenAI 协议]
 *
 * CopilotKit 1.63 的运行时是 v2（基于 AG-UI 协议）：
 * - 用 `createCopilotRuntimeHandler({ runtime, basePath, cors })` 暴露端点
 * - runtime 内放自定义 agent —— 这里我们写 `FastAPIProxyAgent`，
 *   实现 AbstractAgent（来自 @ag-ui/client）：
 *     run(input) → Observable<BaseEvent>
 *   内部 fetch 到 FastAPI，吐一段文本，包成 AG-UI 事件流。
 */

import { Hono } from "hono";
import { serve } from "@hono/node-server";
import {
  CopilotRuntime,
  createCopilotRuntimeHandler,
} from "@copilotkit/runtime/v2";
import { AbstractAgent, EventType } from "@ag-ui/client";
import { Observable } from "rxjs";
import type { BaseEvent, RunAgentInput } from "@ag-ui/client";

const FASTAPI_BASE_URL =
  process.env.FASTAPI_BASE_URL ?? "http://localhost:8000";

/**
 * 把 CopilotKit 发来的消息格式转成 OpenAI ChatCompletion 格式
 */
function toOpenAIMessages(
  input: RunAgentInput,
): Array<{ role: string; content: string }> {
  const msgs = (input.messages ?? []).flatMap((m) => {
    if (m.role === "developer" || m.role === "system") return [];
    if (typeof m.content === "string") {
      return [{ role: m.role, content: m.content }];
    }
    // 数组内容（多 part），只取 text
    const text = (m.content ?? [])
      .filter((p: any) => p.type === "text")
      .map((p: any) => p.text)
      .join("\n");
    return [{ role: m.role, content: text }];
  });
  return msgs.length > 0
    ? msgs
    : [{ role: "user", content: input.text ?? "" }];
}

/**
 * FastAPIProxyAgent —— 直接代理到后端 OpenAI 兼容端点。
 *
 * run() 实现要点（AG-UI 协议最小集）：
 *   1. TextMessageStart：标记开始一段文本消息
 *   2. TextMessageContent：发送完整 / 增量文本
 *   3. TextMessageEnd：标记消息结束
 *   4. RunFinished：标记 run 结束 + 成功 / 失败 outcome
 */
class FastAPIProxyAgent extends AbstractAgent {
  /**
   * run() 必须是 sync 返回 Observable<BaseEvent>；async 包一层会让
   * 父类的 runAgent 拿到 Promise 而不是 Observable，pipe 阶段直接 500。
   */
  run(input: RunAgentInput): Observable<BaseEvent> {
    const runId = input.runId;
    const threadId = input.threadId;
    const messageId = `msg-${runId}`;
    return new Observable<BaseEvent>((subscriber) => {
      void (async () => {
        subscriber.next({
          type: EventType.RUN_STARTED,
          threadId,
          runId,
        } as BaseEvent);
        subscriber.next({
          type: EventType.TEXT_MESSAGE_START,
          threadId,
          runId,
          messageId,
          role: "assistant",
        } as BaseEvent);

        try {
          const openaiMessages = toOpenAIMessages(input);
          const resp = await fetch(
            `${FASTAPI_BASE_URL}/v1/chat/completions`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                model: "agent-jojo",
                messages: openaiMessages,
                stream: false,
                temperature: 0.7,
              }),
            },
          );
          if (!resp.ok) {
            const errBody = await resp.text();
            throw new Error(
              `FastAPI ${resp.status}: ${errBody.slice(0, 200)}`,
            );
          }
          const body = (await resp.json()) as {
            choices: Array<{ message: { content: string } }>;
            agent_jojo?: {
              citations?: Array<{
                index: number;
                result_id: string;
                snippet: string;
              }>;
              query?: string;
              rag_used?: boolean;
            };
          };
          const content: string =
            body?.choices?.[0]?.message?.content ?? "(无响应)";
          subscriber.next({
            type: EventType.TEXT_MESSAGE_CONTENT,
            threadId,
            runId,
            messageId,
            delta: content,
          } as BaseEvent);
          subscriber.next({
            type: EventType.TEXT_MESSAGE_END,
            threadId,
            runId,
            messageId,
          } as BaseEvent);

          // Generative UI：把 RAG citations 通过 tool_call 事件传给前端。
          // 前端 useCopilotAction({ name: "render_citations" }) 会渲染
          // 可展开的引用列表（react 端 inline 在 chat 气泡下方）。
          const ext = body?.agent_jojo;
          if (ext && ext.citations && ext.citations.length > 0) {
            const toolCallId = `cite-${runId}`;
            subscriber.next({
              type: "TOOL_CALL_START" as any,
              threadId,
              runId,
              toolCallId,
              toolCallName: "render_citations",
              parentMessageId: messageId,
            } as BaseEvent);
            subscriber.next({
              type: "TOOL_CALL_ARGS" as any,
              threadId,
              runId,
              toolCallId,
              delta: JSON.stringify({
                query: ext.query ?? "",
                citations: ext.citations,
              }),
            } as BaseEvent);
            subscriber.next({
              type: "TOOL_CALL_END" as any,
              threadId,
              runId,
              toolCallId,
            } as BaseEvent);
          }
          subscriber.next({
            type: EventType.RUN_FINISHED,
            threadId,
            runId,
          } as BaseEvent);
          subscriber.complete();
        } catch (err) {
          subscriber.next({
            type: EventType.RUN_ERROR,
            threadId,
            runId,
            message: err instanceof Error ? err.message : String(err),
          } as BaseEvent);
          subscriber.complete();
        }
      })();
    });
  }
}

const copilotKit = new CopilotRuntime({
  agents: {
    agent_jojo: new FastAPIProxyAgent(),
  },
});

const handler = createCopilotRuntimeHandler({
  runtime: copilotKit,
  basePath: "/copilotkit",
  // single-route：客户端 POST 一条 URL，body 里 { method, params, body }
  // 而不是按路径分（multi-route 默认是 /agents/<name>/run 等等）。
  // 我们 CopilotKit 1.63 client 默认发的就是 single-route。
  mode: "single-route",
  cors: true,
});

const app = new Hono();

app.get("/healthz", (c) =>
  c.json({
    status: "ok",
    runtime: "copilotkit-v2",
    upstream: `${FASTAPI_BASE_URL}/v1/chat/completions`,
  }),
);

// CopilotKit 内部按 method + path 路由；一律转给 handler
app.all("/copilotkit", (c) => handler(c.req.raw));
app.all("/copilotkit/*", (c) => handler(c.req.raw));

const port = Number(process.env.RUNTIME_PORT ?? 4000);
console.log(`[copilotkit-v2] listening on http://localhost:${port}`);
console.log(`[copilotkit-v2] upstream=${FASTAPI_BASE_URL}/v1/chat/completions`);

serve({ fetch: app.fetch, port });
