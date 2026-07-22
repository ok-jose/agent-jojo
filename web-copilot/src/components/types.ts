/**
 * 与后端 app.models.schemas 的子集对应（前端 type-only 镜像）。
 * 字段命名都用 snake_case 镜像 FastAPI Pydantic model。
 */

export interface DocumentInfo {
  id: string;
  filename: string;
  mime_type: string | null;
  status: string;
  created_at: string | null;
}

export interface DocumentUploadResponse {
  document_id: string;
  filename: string;
  status: string;
  chunk_count: number;
  message: string;
}

export interface Citation {
  index: number;
  result_id: string;
  snippet: string;
}

export interface RetrievalResult {
  id: string;
  content: string;
  score?: number;
  source?: string;
}
