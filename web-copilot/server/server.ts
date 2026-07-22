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

import { serve } from "@hono/node-server";
import {
  CopilotRuntime,
  createCopilotHonoHandler,
} from "@copilotkit/runtime/v2";
import { AbstractAgent, EventType } from "@ag-ui/client";
import { Observable } from "rxjs";
import type { BaseEvent, RunAgentInput } from "@ag-ui/client";

const FASTAPI_BASE_URL =
  process.env.FASTAPI_BASE_URL ?? "http://localhost:8000";

const FASTAPI_CHAT_PATH =
  process.env.FASTAPI_CHAT_PATH ?? "/api/v1/chat";

/**
 * 把 CopilotKit 发来的消息格式转成 agent-jojo ChatRequest 格式
 */
function toChatMessages(
  input: RunAgentInput,
): Array<{ role: string; content: string }> {
  const msgs = (input.messages ?? []).flatMap((m) => {
    if (m.role === "developer" || m.role === "system") return [];
    if (typeof m.content === "string") {
      return [{ role: m.role, content: m.content }];
    }
    const text = (m.content ?? [])
      .filter((p: any) => p.type === "text")
      .map((p: any) => p.text)
      .join("\n");
    return [{ role: m.role, content: text }];
  });
  return msgs.length > 0
    ? msgs
    : [{ role: "user", content: "" }];
}

/**
 * FastAPIProxyAgent —— 直接代理到后端 /api/v1/chat 端点。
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
          const chatMessages = toChatMessages(input);
          const resp = await fetch(
            `${FASTAPI_BASE_URL}${FASTAPI_CHAT_PATH}`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                model: "agent-jojo",
                messages: chatMessages,
                stream: false,
                temperature: 0.7,
                use_rag: null,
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
            content: string;
            citations?: Array<{
              index: number;
              result_id: string;
              snippet: string;
            }>;
            rag_used?: boolean;
            trace_id?: string;
          };
          const content: string = body?.content ?? "(无响应)";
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
          // 前端 useFrontendTool({ name: "render_citations" }) 会渲染
          // 可展开的引用列表（react 端 inline 在 chat 气泡下方）。
          if (body.citations && body.citations.length > 0) {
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
                citations: body.citations,
                rag_used: body.rag_used,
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
    agent_jojo: new FastAPIProxyAgent() as unknown as AbstractAgent,
  },
});

const app = createCopilotHonoHandler({
  runtime: copilotKit,
  basePath: "/copilotkit",
  mode: "single-route",
});

app.get("/healthz", (c) =>
  c.json({
    status: "ok",
    runtime: "copilotkit-v2",
    upstream: `${FASTAPI_BASE_URL}/v1/chat/completions`,
  }),
);

const port = Number(process.env.RUNTIME_PORT ?? 4000);
console.log(`[copilotkit-v2] listening on http://localhost:${port}`);
console.log(`[copilotkit-v2] upstream=${FASTAPI_BASE_URL}/v1/chat/completions`);

serve({ fetch: app.fetch, port });
