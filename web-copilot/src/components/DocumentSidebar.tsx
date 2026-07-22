/**
 * DocumentSidebar —— 显示已上传文档列表。
 *
 * 数据流：GET /api/v1/documents → DocumentInfo[]，
 * vite proxy 转发到 FastAPI :8000/api/v1/documents。
 *
 * 状态展示：
 *   - ready：绿底（embedding + BM25 都已就绪）
 *   - embedding_failed：黄底（已存 PG 但 RAG 不可用，见 commit cdf9dc3）
 *   - 其它：灰底
 */

import { useEffect, useState } from "react";
import { DocumentUpload } from "./DocumentUpload";
import type { DocumentInfo } from "./types";

const STATUS_COLOR: Record<string, string> = {
  ready: "#0a3d0a",
  embedding_failed: "#3d3a0a",
};

const STATUS_LABEL: Record<string, string> = {
  ready: "已就绪",
  embedding_failed: "embedding 失败",
};

function StatusBadge({ status }: { status: string }) {
  const bg = STATUS_COLOR[status] ?? "#2a2a2a";
  const label = STATUS_LABEL[status] ?? status;
  return (
    <span
      style={{
        background: bg,
        color: "#fff",
        fontSize: 11,
        padding: "2px 6px",
        borderRadius: 4,
      }}
    >
      {label}
    </span>
  );
}

export function DocumentSidebar({
  refreshSignal,
  onUploaded,
}: {
  refreshSignal: number;
  onUploaded: () => void;
}) {
  const [docs, setDocs] = useState<DocumentInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchDocs = async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await fetch("/api/v1/documents");
      if (!r.ok) {
        setError(`HTTP ${r.status}`);
        return;
      }
      const data = (await r.json()) as DocumentInfo[];
      setDocs(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchDocs();
  }, [refreshSignal]);

  return (
    <aside
      style={{
        width: 280,
        padding: 16,
        borderRight: "1px solid #1a1a1a",
        background: "#f8f8f8",
        height: "100vh",
        overflow: "auto",
        boxSizing: "border-box",
      }}
    >
      <DocumentUpload onUploaded={onUploaded} />

      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <strong style={{ fontSize: 14 }}>📚 文档</strong>
        <button
          onClick={fetchDocs}
          disabled={loading}
          style={{
            marginLeft: "auto",
            padding: "4px 10px",
            fontSize: 12,
            background: "#fff",
            border: "1px solid #d0d0d0",
            borderRadius: 4,
            cursor: "pointer",
          }}
        >
          {loading ? "..." : "刷新"}
        </button>
      </div>

      {error && (
        <div
          style={{
            background: "#ffe0e0",
            color: "#a00",
            fontSize: 12,
            padding: 8,
            borderRadius: 4,
            marginBottom: 12,
          }}
        >
          {error}
        </div>
      )}

      {docs.length === 0 && !loading && !error && (
        <div style={{ color: "#888", fontSize: 12, fontStyle: "italic" }}>
          暂无文档
        </div>
      )}

      {docs.map((d) => (
        <div
          key={d.id}
          style={{
            background: "#fff",
            border: "1px solid #e0e0e0",
            borderRadius: 6,
            padding: "8px 10px",
            marginBottom: 8,
            fontSize: 12,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 4 }}>{d.filename}</div>
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <StatusBadge status={d.status} />
            <span style={{ color: "#888", marginLeft: "auto" }}>
              {d.created_at?.slice(0, 10) ?? "-"}
            </span>
          </div>
        </div>
      ))}
    </aside>
  );
}
