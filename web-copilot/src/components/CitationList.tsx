/**
 * CitationList —— RAG 检索的引用卡片列表（inline 在 chat 气泡下方）。
 *
 * 由 useCopilotAction({ name: "render_citations", render }) 触发。
 * 后端 FastAPIProxyAgent 发 ToolCall 事件时透传 agent_jojo.citations 数据。
 */

import type { Citation } from "./types";

export interface RenderCitationsArgs {
  citations?: Citation[];
  query?: string;
}

export function CitationList({ args }: { args: RenderCitationsArgs }) {
  const citations = args.citations ?? [];
  if (citations.length === 0) {
    return null;
  }
  return (
    <div
      style={{
        background: "#f0f7ff",
        border: "1px solid #c3d9f0",
        borderRadius: 6,
        padding: "10px 12px",
        margin: "6px 0",
        fontSize: 12,
      }}
    >
      {args.query && (
        <div style={{ fontWeight: 600, marginBottom: 6 }}>
          📎 检索：<span style={{ fontStyle: "italic" }}>"{args.query}"</span>
        </div>
      )}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {citations.map((c) => (
          <details
            key={`${c.index}-${c.result_id}`}
            style={{
              background: "#fff",
              border: "1px solid #d0e0f0",
              borderRadius: 4,
              padding: "6px 8px",
            }}
          >
            <summary style={{ cursor: "pointer", fontWeight: 600 }}>
              <span style={{ color: "#0066cc" }}>[{c.index}]</span>{" "}
              <code style={{ fontSize: 11, color: "#666" }}>{c.result_id.slice(0, 16)}…</code>
            </summary>
            <pre
              style={{
                margin: "6px 0 0",
                fontSize: 11,
                lineHeight: 1.4,
                whiteSpace: "pre-wrap",
                fontFamily: "ui-monospace, monospace",
              }}
            >
              {c.snippet}
            </pre>
          </details>
        ))}
      </div>
    </div>
  );
}
