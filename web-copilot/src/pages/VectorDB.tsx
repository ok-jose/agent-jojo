import { useState, useEffect, useCallback } from "react";
import { Database, Search, FileText, RefreshCw } from "lucide-react";

interface Chunk {
  id: string;
  text: string;
  document_id: string;
  chunk_index: number;
}

interface SearchHit {
  id: string;
  text: string;
  document_id: string;
  chunk_index: number;
  distance: number;
}

interface DocumentStats {
  document_id: string;
  count: number;
}

const API_BASE = "/api/v1";

export function VectorDB() {
  const [stats, setStats] = useState<{
    total_chunks: number;
    document_count: number;
    documents: DocumentStats[];
  } | null>(null);
  const [chunks, setChunks] = useState<Chunk[]>([]);
  const [limit, setLimit] = useState(10);
  const [offset, setOffset] = useState(0);
  const [isLoading, setIsLoading] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [topK, setTopK] = useState(5);
  const [searchResults, setSearchResults] = useState<SearchHit[]>([]);
  const [isSearching, setIsSearching] = useState(false);

  const fetchStats = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/documents/stats`);
      const data = await res.json();
      setStats(data);
    } catch (err) {
      console.error("Failed to fetch stats:", err);
    }
  }, []);

  const fetchChunks = useCallback(async () => {
    setIsLoading(true);
    try {
      const res = await fetch(`${API_BASE}/documents/chunks?limit=${limit}&offset=${offset}`);
      const data = await res.json();
      setChunks(data.chunks || []);
    } catch (err) {
      console.error("Failed to fetch chunks:", err);
    } finally {
      setIsLoading(false);
    }
  }, [limit, offset]);

  useEffect(() => {
    fetchStats();
    fetchChunks();
  }, [fetchStats, fetchChunks]);

  const handleSearch = useCallback(async () => {
    if (!searchQuery.trim()) return;

    setIsSearching(true);
    try {
      const res = await fetch(`${API_BASE}/documents/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: searchQuery, top_k: topK }),
      });
      const data = await res.json();
      setSearchResults(data.hits || []);
    } catch (err) {
      console.error("Search failed:", err);
    } finally {
      setIsSearching(false);
    }
  }, [searchQuery, topK]);

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">🔍 向量库</h1>
          <p className="text-gray-500 text-sm">agent_knowledge 集合 · bge-m3 1024 维 · L2 距离</p>
        </div>
        <button
          onClick={() => {
            fetchStats();
            fetchChunks();
          }}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 flex items-center gap-2"
        >
          <RefreshCw className="w-4 h-4" /> 刷新
        </button>
      </div>

      <div className="grid grid-cols-3 gap-6">
        <div className="col-span-2">
          <div className="bg-white rounded-lg border p-4 mb-6">
            <div className="flex items-center gap-2 mb-4">
              <Database className="w-5 h-5" />
              <span className="font-medium">集合统计</span>
            </div>

            {stats ? (
              <div>
                <div className="text-3xl font-bold mb-4">{stats.total_chunks} 个 chunk</div>
                <div className="text-sm mb-3">涉及文档: {stats.document_count} 个</div>
                <div className="space-y-2">
                  {stats.documents.map((doc) => (
                    <div key={doc.document_id} className="flex items-center justify-between bg-gray-50 p-2 rounded">
                      <span className="text-sm font-mono">{doc.document_id.slice(0, 8)}...</span>
                      <span className="text-sm">{doc.count} chunks</span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div className="text-center py-8 text-gray-500">加载中...</div>
            )}
          </div>

          <div className="bg-white rounded-lg border p-4">
            <div className="flex items-center gap-2 mb-4">
              <FileText className="w-5 h-5" />
              <span className="font-medium">数据浏览</span>
            </div>

            <div className="flex items-center gap-4 mb-4">
              <div>
                <label className="text-xs text-gray-500 mb-1 block">每页条数</label>
                <input
                  type="number"
                  value={limit}
                  onChange={(e) => setLimit(Math.min(50, Math.max(5, parseInt(e.target.value) || 10)))}
                  className="w-20 px-3 py-2 border rounded-lg text-sm"
                />
              </div>
              <div>
                <label className="text-xs text-gray-500 mb-1 block">offset</label>
                <input
                  type="number"
                  value={offset}
                  onChange={(e) => setOffset(Math.max(0, parseInt(e.target.value) || 0))}
                  className="w-20 px-3 py-2 border rounded-lg text-sm"
                />
              </div>
            </div>

            {isLoading ? (
              <div className="text-center py-8 text-gray-500">加载中...</div>
            ) : chunks.length > 0 ? (
              <div className="space-y-2 max-h-96 overflow-auto">
                {chunks.map((chunk) => (
                  <div key={chunk.id} className="border rounded-lg p-3">
                    <div className="flex items-center justify-between mb-2">
                      <span className="text-sm font-medium">[{chunk.chunk_index}]</span>
                      <span className="text-xs font-mono text-gray-500">{chunk.document_id.slice(0, 8)}...</span>
                    </div>
                    <div className="text-sm text-gray-700 mb-2 line-clamp-2">{chunk.text}</div>
                    <details>
                      <summary className="text-xs text-blue-600 cursor-pointer">查看完整内容</summary>
                      <pre className="text-xs mt-2 p-2 bg-gray-50 rounded max-h-40 overflow-auto">{chunk.text}</pre>
                    </details>
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-center py-8 text-gray-500">暂无数据</div>
            )}
          </div>
        </div>

        <div className="col-span-1">
          <div className="bg-white rounded-lg border p-4">
            <div className="flex items-center gap-2 mb-4">
              <Search className="w-5 h-5" />
              <span className="font-medium">召回测试</span>
            </div>

            <div className="space-y-4">
              <div>
                <label className="text-xs text-gray-500 mb-1 block">Query</label>
                <textarea
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-full px-3 py-2 border rounded-lg text-sm resize-none"
                  rows={3}
                  placeholder="例如：agent-jojo 用的什么 embedding 模型？"
                />
              </div>

              <div>
                <label className="text-xs text-gray-500 mb-1 block">top_k</label>
                <input
                  type="number"
                  value={topK}
                  onChange={(e) => setTopK(Math.min(10, Math.max(1, parseInt(e.target.value) || 5)))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                />
              </div>

              <button
                onClick={handleSearch}
                disabled={!searchQuery.trim() || isSearching}
                className="w-full px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:bg-gray-400 flex items-center justify-center gap-2"
              >
                {isSearching ? (
                  <RefreshCw className="w-4 h-4 animate-spin" />
                ) : (
                  <Search className="w-4 h-4" />
                )}
                {isSearching ? "搜索中..." : "检索"}
              </button>
            </div>

            {searchResults.length > 0 && (
              <div className="mt-4">
                <div className="text-sm font-medium mb-2">
                  找到 {searchResults.length} 个命中（按 L2 distance 排序，越小越相关）
                </div>
                <div className="space-y-2 max-h-96 overflow-auto">
                  {searchResults.map((hit, rank) => (
                    <div key={hit.id} className="border rounded-lg p-3">
                      <div className="flex items-center justify-between mb-2">
                        <span className="text-sm font-medium">#{rank + 1}</span>
                        <span className="text-xs text-gray-500">distance: {hit.distance.toFixed(3)}</span>
                      </div>
                      <div className="text-xs text-gray-500 mb-1">
                        doc: {hit.document_id.slice(0, 8)}... · chunk: {hit.chunk_index}
                      </div>
                      <div className="text-sm text-gray-700 line-clamp-2">{hit.text}</div>
                      <details>
                        <summary className="text-xs text-blue-600 cursor-pointer mt-1">查看完整内容</summary>
                        <pre className="text-xs mt-1 p-2 bg-gray-50 rounded max-h-32 overflow-auto">{hit.text}</pre>
                      </details>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
