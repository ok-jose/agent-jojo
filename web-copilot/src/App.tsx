import { useState } from "react";
import { CopilotKit } from "@copilotkit/react-core";
import { CopilotChat } from "@copilotkit/react-ui";
import { DocumentSidebar } from "./components/DocumentSidebar";

/**
 * agent-jojo Copilot —— 左侧：已上传文档列表 / 右侧：对话 UI
 *
 * CopilotKit runtime: vite proxy → :4000/runtime → :8000/FastAPI
 * 文档侧栏: 直接 fetch /api/v1/documents（不带 chat 协议）
 */

export function App() {
  // 文档上传后会 +1，sidebar 重新拉列表（在后续 commit 接上传组件时触发）
  const [docRefresh, setDocRefresh] = useState(0);

  return (
    <CopilotKit runtimeUrl="/api/copilotkit" agent="agent_jojo">
      <div style={{ display: "flex", flexDirection: "column", height: "100vh", fontFamily: "system-ui, sans-serif" }}>
        <header
          style={{
            padding: "12px 20px",
            background: "#0a0a0a",
            color: "#fff",
            borderBottom: "1px solid #1a1a1a",
            display: "flex",
            alignItems: "center",
            gap: 16,
            flexShrink: 0,
          }}
        >
          <strong>agent-jojo Copilot</strong>
          <span style={{ opacity: 0.6, fontSize: 13 }}>
            FastAPI + LangGraph + RAG + trace
          </span>
        </header>

        <div style={{ display: "flex", flex: 1, overflow: "hidden" }}>
          <DocumentSidebar refreshSignal={docRefresh} onUploaded={handleUploaded} />
          <main style={{ flex: 1, overflow: "auto", minWidth: 0 }}>
            <CopilotChat
              labels={{
                title: "agent-jojo",
                initial:
                  "你好，问任何关于文档 / Agent / trace / RAG 的问题。我会自动门 RAG 并带 [1] [2] 引用回答。",
              }}
            />
          </main>
        </div>
      </div>
    </CopilotKit>
  );
}
