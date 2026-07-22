/**
 * DocumentUpload —— 文件上传组件（内嵌于 DocumentSidebar 顶部）。
 *
 * 上传流：
 *   1. 用户选 PDF / txt / md（最常见）
 *   2. 多部分表单 POST /api/v1/documents/upload
 *   3. 响应携带上传状态（ready vs embedding_failed，见 commit cdf9dc3）
 *   4. 成功回调 onUploaded() → 父级 DocumentSidebar refetch
 */

import { useRef, useState } from "react";
import type { DocumentUploadResponse } from "./types";

export function DocumentUpload({ onUploaded }: { onUploaded: () => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleUpload = async () => {
    const file = fileRef.current?.files?.[0];
    if (!file) {
      setError("选个文件先");
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      const r = await fetch("/api/v1/documents/upload", {
        method: "POST",
        body: form,
      });
      if (!r.ok) {
        const txt = await r.text();
        setError(`HTTP ${r.status}: ${txt.slice(0, 120)}`);
        return;
      }
      const body = (await r.json()) as DocumentUploadResponse;
      if (body.status === "ready") {
        onUploaded();
      } else if (body.status === "embedding_failed") {
        // 上传成功但 embedding 出错；让 sidebar 列出，但告知
        onUploaded();
        setError("embedding 失败，文档仅入 PG");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div
      style={{
        background: "#fff",
        border: "1px solid #e0e0e0",
        borderRadius: 6,
        padding: "8px 10px",
        marginBottom: 12,
      }}
    >
      <input ref={fileRef} type="file" accept=".pdf,.txt,.md,.docx" disabled={uploading} style={{ fontSize: 11 }} />
      <button
        onClick={handleUpload}
        disabled={uploading}
        style={{
          marginTop: 6,
          width: "100%",
          padding: "6px 0",
          background: uploading ? "#888" : "#0a0a0a",
          color: "#fff",
          border: "none",
          borderRadius: 4,
          cursor: uploading ? "not-allowed" : "pointer",
          fontSize: 13,
        }}
      >
        {uploading ? "上传中..." : "📤 上传"}
      </button>
      {error && (
        <div
          style={{
            marginTop: 6,
            color: "#a00",
            fontSize: 11,
          }}
        >
          {error}
        </div>
      )}
    </div>
  );
}
