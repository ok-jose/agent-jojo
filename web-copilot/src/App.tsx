import { useState } from "react";
import { CopilotKit, useCopilotAction } from "@copilotkit/react-core";
import { CopilotChat } from "@copilotkit/react-ui";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { DocumentSidebar } from "./components/DocumentSidebar";
import { CitationList } from "./components/CitationList";
import { Navigation } from "./components/Navigation";
import { AgentTestbed } from "./pages/AgentTestbed";
import { TraceDashboard } from "./pages/TraceDashboard";
import { VectorDB } from "./pages/VectorDB";
import { Evaluator } from "./pages/Evaluator";

/**
 * agent-jojo Copilot —— 多页结构（v2）
 *
 * 路由（Navigation.tsx 侧栏固定 w-56，左侧 224px；右侧内容靠 ml-56 让位）：
 *   /                对话（CopilotChat + DocumentSidebar）
 *   /agent-testbed   Agent 测试台（手动 invoke / 编排器）
 *   /trace           Trace 看板（list / detail / stats）
 *   /vectors         向量库（Milvus 集合 stats / chunks / search）
 *   /evaluator       Evaluator 调试器（mock output → 多维度打分）
 *
 * <CopilotKit> 包在最外层，所有路由都能拿到 context；
 * 实际只在 ChatPage 用 useCopilotAction，其它页面纯 fetch /api/v1/*。
 * <BrowserRouter> 嵌在 <CopilotKit> 里：react-router 不依赖 provider，但反过来无害。
 */

/**
 * 渲染 RAG 引用卡片。必须挂在 <CopilotKit> 下，且仅在 chat 路由挂载时注册。
 * 切到 /agent-testbed 时 ChatPage 卸载，action 自动注销；切回 / 重新注册。
 */
function RenderCitationsAction() {
  useCopilotAction({
    name: "render_citations",
    description: "渲染 RAG 检索的引用卡片（inline 在 chat 气泡下方）",
    available: "frontend",
    parameters: [
      { name: "query", type: "string", description: "原始查询" },
      {
        name: "citations",
        type: "object[]",
        description: "引用数组：{index, result_id, snippet}",
      },
    ],
    render: ({ args }: { args: Record<string, unknown> }) => (
      <CitationList
        args={
          args as {
            query?: string;
            citations?: { index: number; result_id: string; snippet: string }[];
          }
        }
      />
    ),
  });
  return null;
}

function ChatPage() {
  const [docRefresh, setDocRefresh] = useState(0);
  return (
    <div style={{ display: "flex", flex: 1, overflow: "hidden" }}>
      <RenderCitationsAction />
      <DocumentSidebar
        refreshSignal={docRefresh}
        onUploaded={() => setDocRefresh((n) => n + 1)}
      />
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
  );
}

export function App() {
  return (
    <CopilotKit runtimeUrl="/api/copilotkit" agent="agent_jojo">
      <BrowserRouter>
        <Navigation />
        <div
          style={{
            marginLeft: 224, // Tailwind w-56 = 14rem = 224px，让出 Navigation 固定侧栏
            display: "flex",
            flexDirection: "column",
            height: "100vh",
          }}
        >
          <Routes>
            <Route path="/" element={<ChatPage />} />
            <Route path="/agent-testbed" element={<AgentTestbed />} />
            <Route path="/trace" element={<TraceDashboard />} />
            <Route path="/vectors" element={<VectorDB />} />
            <Route path="/evaluator" element={<Evaluator />} />
          </Routes>
        </div>
      </BrowserRouter>
    </CopilotKit>
  );
}
