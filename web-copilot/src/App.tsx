import { CopilotKit } from "@copilotkit/react-core";
import { CopilotChat } from "@copilotkit/react-ui";

/**
 * agent-jojo Copilot — CopilotKit 接通 FastAPI /chat。
 *
 * 客户端走 /api/copilotkit/...（vite proxy 转发到本机 :4000 的 runtime server，
 * runtime server 又是 OpenAI 适配器，把 CopilotKit 协议翻译成 OpenAI 兼容
 * 请求打到 FastAPI 的 /chat 端点）。
 *
 * agent 名 "agent_jojo" 与后端 OpenAICompatibleEndpoint 的 agent 一致（未
 * 启用多 agent 时任意字符串均可）。
 */
export function App() {
  return (
    <CopilotKit runtimeUrl="/api/copilotkit" agent="agent_jojo">
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          height: "100vh",
          fontFamily: "system-ui, sans-serif",
        }}
      >
        <header
          style={{
            padding: "12px 20px",
            background: "#0a0a0a",
            color: "#fff",
            borderBottom: "1px solid #1a1a1a",
          }}
        >
          <strong>agent-jojo Copilot</strong>
          <span style={{ marginLeft: 12, opacity: 0.6, fontSize: 13 }}>
            FastAPI + LangGraph + RAG + trace
          </span>
        </header>
        <main style={{ flex: 1, overflow: "auto" }}>
          <CopilotChat
            labels={{
              title: "agent-jojo",
              initial:
                "你好，问任何关于文档 / Agent / trace / RAG 的问题。我会自动门 RAG 并带 [N] 引用回答。",
            }}
          />
        </main>
      </div>
    </CopilotKit>
  );
}
