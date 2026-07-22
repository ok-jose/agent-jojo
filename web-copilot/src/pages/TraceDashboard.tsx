import { useState, useEffect, useCallback } from "react";
import { RefreshCw, List, Search, AlertCircle, CheckCircle, XCircle, AlertTriangle } from "lucide-react";

interface TraceRecord {
  trace_id: string;
  created_at: string;
  agent_name: string;
  status: string;
  total_cost_usd: number;
  total_tokens: number;
  total_latency_ms: number;
  error_summary?: string;
}

interface TraceSpan {
  span_id: string;
  parent_span_id: string | null;
  operation: string;
  start_time: number;
  end_time: number;
  attributes: Record<string, unknown>;
  error?: string;
}

interface TraceEvent {
  span_id: string;
  name: string;
  timestamp: number;
  attributes: Record<string, unknown>;
}

const API_BASE = "/api/v1";

export function TraceDashboard() {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [selectedTraceId, setSelectedTraceId] = useState<string>("");
  const [spans, setSpans] = useState<TraceSpan[]>([]);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [viewMode, setViewMode] = useState<"tree" | "timeline">("tree");

  const [statusFilter, setStatusFilter] = useState<string[]>([]);
  const [agentFilter, setAgentFilter] = useState<string[]>([]);

  const fetchTraces = useCallback(async () => {
    setIsLoading(true);
    try {
      const res = await fetch(`${API_BASE}/traces`);
      const data = await res.json();
      setTraces(data.traces || []);
    } catch (err) {
      console.error("Failed to fetch traces:", err);
    } finally {
      setIsLoading(false);
    }
  }, []);

  const fetchTraceDetail = useCallback(async (traceId: string) => {
    try {
      const res = await fetch(`${API_BASE}/traces/${traceId}`);
      const data = await res.json();
      setSpans(data.spans || []);
      setEvents(data.events || []);
    } catch (err) {
      console.error("Failed to fetch trace detail:", err);
    }
  }, []);

  useEffect(() => {
    fetchTraces();
  }, [fetchTraces]);

  useEffect(() => {
    if (selectedTraceId) {
      fetchTraceDetail(selectedTraceId);
    }
  }, [selectedTraceId, fetchTraceDetail]);

  const statuses = [...new Set(traces.map((t) => t.status))];
  const agents = [...new Set(traces.map((t) => t.agent_name).filter(Boolean))];

  const filteredTraces = traces.filter(
    (t) =>
      (statusFilter.length === 0 || statusFilter.includes(t.status)) &&
      (agentFilter.length === 0 || agentFilter.includes(t.agent_name))
  );

  const total = traces.length;
  const successCount = traces.filter((t) => t.status === "success").length;
  const degradedCount = traces.filter((t) => t.status === "degraded").length;
  const failedCount = traces.filter((t) => t.status === "failed").length;
  const successRate = total > 0 ? (successCount + degradedCount) / total : 0;
  const totalCost = traces.reduce((sum, t) => sum + (t.total_cost_usd || 0), 0);
  const totalTokens = traces.reduce((sum, t) => sum + (t.total_tokens || 0), 0);
  const latencies = traces.map((t) => t.total_latency_ms).filter(Boolean);
  const p50 = latencies.length > 0 ? sortedMedian(latencies) : 0;
  const p99 = latencies.length > 0 ? latencies.sort((a, b) => a - b)[Math.floor(latencies.length * 0.99)] : 0;

  function sortedMedian(arr: number[]): number {
    const sorted = [...arr].sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 !== 0 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  }

  const eventsBySpan = events.reduce((acc, e) => {
    (acc[e.span_id] = acc[e.span_id] || []).push(e);
    return acc;
  }, {} as Record<string, TraceEvent[]>);

  const buildSpanTree = (parentId: string | null): TraceSpan[] => {
    const children = spans.filter((s) => s.parent_span_id === parentId);
    return children;
  };

  const renderSpanTree = (parentId: string | null, depth: number = 0) => {
    const children = buildSpanTree(parentId);
    if (children.length === 0) return null;

    return (
      <div className="space-y-1">
        {children.map((span) => {
          const latencyMs = span.end_time && span.start_time
            ? Math.round((span.end_time - span.start_time) * 1000 * 100) / 100
            : null;
          const spanEvents = eventsBySpan[span.span_id] || [];

          return (
            <div key={span.span_id} className="border-l-2 pl-3 ml-2" style={{ borderColor: span.error ? "#ef4444" : "#3b82f6" }}>
              <div
                className={`flex items-center gap-2 p-2 rounded ${span.error ? "bg-red-50" : "bg-gray-50"}`}
                style={{ paddingLeft: `${depth * 12 + 8}px` }}
              >
                <span className="font-medium text-sm">{span.operation}</span>
                {latencyMs !== null && (
                  <span className="text-xs text-gray-500">{latencyMs}ms</span>
                )}
                {span.error && (
                  <AlertCircle className="w-4 h-4 text-red-500" />
                )}
              </div>

              {span.attributes && Object.keys(span.attributes).length > 0 && (
                <div className="ml-4 mt-1">
                  <div className="text-xs text-gray-500 mb-1">attributes</div>
                  <pre className="text-xs bg-white p-2 rounded max-h-32 overflow-auto">
                    {JSON.stringify(span.attributes, null, 2)}
                  </pre>
                </div>
              )}

              {span.error && (
                <div className="ml-4 text-xs text-red-600 mt-1">error: {span.error}</div>
              )}

              {spanEvents.length > 0 && (
                <div className="ml-4 mt-2">
                  <div className="text-xs text-gray-500 mb-1">events ({spanEvents.length})</div>
                  {spanEvents.map((e, i) => (
                    <div key={i} className="text-xs bg-gray-100 p-1 rounded mt-1">
                      <span className="font-medium">{e.name}</span>
                      <pre className="mt-1">{JSON.stringify(e.attributes, null, 2)}</pre>
                    </div>
                  ))}
                </div>
              )}

              {renderSpanTree(span.span_id, depth + 1)}
            </div>
          );
        })}
      </div>
    );
  };

  const renderTimeline = () => {
    if (spans.length === 0) return null;

    const baseTime = Math.min(...spans.map((s) => s.start_time));
    const maxEnd = Math.max(...spans.map((s) => s.end_time || s.start_time));
    const totalDuration = (maxEnd - baseTime) * 1000;

    return (
      <div className="relative">
        <div className="absolute left-0 top-0 bottom-0 w-px bg-gray-300" />
        {spans.map((span) => {
          const startOffset = ((span.start_time - baseTime) / (maxEnd - baseTime)) * 100;
          const duration = ((span.end_time - span.start_time) / (maxEnd - baseTime)) * 100;
          const latencyMs = span.end_time && span.start_time
            ? Math.round((span.end_time - span.start_time) * 1000 * 100) / 100
            : null;

          return (
            <div key={span.span_id} className="flex items-center gap-2 mb-2 relative">
              <div className="w-32 text-xs flex-shrink-0 truncate">{span.operation}</div>
              <div className="flex-1 h-6 bg-gray-100 rounded relative overflow-hidden">
                <div
                  className={`absolute h-full rounded ${span.error ? "bg-red-500" : "bg-blue-500"}`}
                  style={{
                    left: `${startOffset}%`,
                    width: `${duration}%`,
                  }}
                />
                <div className="absolute inset-0 flex items-center justify-center text-xs text-gray-600">
                  {latencyMs}ms
                </div>
              </div>
            </div>
          );
        })}
        <div className="flex justify-between mt-2 text-xs text-gray-500">
          <span>0ms</span>
          <span>{Math.round(totalDuration)}ms</span>
        </div>
      </div>
    );
  };

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">📊 Trace 看板</h1>
          <p className="text-gray-500 text-sm">可观测性：总览 / 列表 / 详情 / 统计</p>
        </div>
        <button
          onClick={fetchTraces}
          disabled={isLoading}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:bg-gray-400 flex items-center gap-2"
        >
          {isLoading ? <RefreshCw className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
          刷新数据
        </button>
      </div>

      <div className="grid grid-cols-5 gap-4 mb-6">
        <div className="bg-gray-50 rounded-lg p-4">
          <div className="text-sm text-gray-500">📦 总 trace</div>
          <div className="text-2xl font-bold">{total}</div>
        </div>
        <div className="bg-gray-50 rounded-lg p-4">
          <div className="text-sm text-gray-500">✅ 成功率</div>
          <div className="text-2xl font-bold">{(successRate * 100).toFixed(1)}%</div>
          <div className="text-xs text-gray-500">
            {successCount} success / {degradedCount} degraded / {failedCount} failed
          </div>
        </div>
        <div className="bg-gray-50 rounded-lg p-4">
          <div className="text-sm text-gray-500">💰 总 cost</div>
          <div className="text-2xl font-bold">¥{totalCost.toFixed(6)}</div>
        </div>
        <div className="bg-gray-50 rounded-lg p-4">
          <div className="text-sm text-gray-500">🎯 总 tokens</div>
          <div className="text-2xl font-bold">{totalTokens.toLocaleString()}</div>
        </div>
        <div className="bg-gray-50 rounded-lg p-4">
          <div className="text-sm text-gray-500">⚡ P99 latency</div>
          <div className="text-2xl font-bold">{p99}ms</div>
          <div className="text-xs text-gray-500">P50={p50}ms</div>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-6">
        <div className="col-span-2">
          <div className="bg-white rounded-lg border p-4">
            <div className="flex items-center gap-2 mb-4">
              <List className="w-5 h-5" />
              <span className="font-medium">Trace 列表</span>
              <span className="text-xs text-gray-500">({filteredTraces.length} / {total})</span>
            </div>

            <div className="flex gap-4 mb-4">
              <div className="flex-1">
                <label className="text-xs text-gray-500 mb-1 block">按 status 过滤</label>
                <select
                  multiple
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(Array.from(e.target.selectedOptions).map((o) => o.value))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                >
                  {statuses.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </div>
              <div className="flex-1">
                <label className="text-xs text-gray-500 mb-1 block">按 agent 过滤</label>
                <select
                  multiple
                  value={agentFilter}
                  onChange={(e) => setAgentFilter(Array.from(e.target.selectedOptions).map((o) => o.value))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                >
                  {agents.map((a) => (
                    <option key={a} value={a}>{a}</option>
                  ))}
                </select>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b">
                    <th className="text-left py-2 px-3">trace_id</th>
                    <th className="text-left py-2 px-3">created_at</th>
                    <th className="text-left py-2 px-3">agent_name</th>
                    <th className="text-left py-2 px-3">status</th>
                    <th className="text-right py-2 px-3">tokens</th>
                    <th className="text-right py-2 px-3">cost</th>
                    <th className="text-right py-2 px-3">latency</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTraces.map((trace) => (
                    <tr
                      key={trace.trace_id}
                      className={`border-b hover:bg-gray-50 cursor-pointer ${
                        selectedTraceId === trace.trace_id ? "bg-blue-50" : ""
                      }`}
                      onClick={() => setSelectedTraceId(trace.trace_id)}
                    >
                      <td className="py-2 px-3 font-mono text-xs">{trace.trace_id.slice(-12)}</td>
                      <td className="py-2 px-3 text-xs">{trace.created_at}</td>
                      <td className="py-2 px-3">{trace.agent_name || "-"}</td>
                      <td className="py-2 px-3">
                        {trace.status === "success" && (
                          <span className="flex items-center gap-1 text-green-600">
                            <CheckCircle className="w-4 h-4" /> {trace.status}
                          </span>
                        )}
                        {trace.status === "degraded" && (
                          <span className="flex items-center gap-1 text-yellow-600">
                            <AlertTriangle className="w-4 h-4" /> {trace.status}
                          </span>
                        )}
                        {trace.status === "failed" && (
                          <span className="flex items-center gap-1 text-red-600">
                            <XCircle className="w-4 h-4" /> {trace.status}
                          </span>
                        )}
                      </td>
                      <td className="py-2 px-3 text-right">{trace.total_tokens || "-"}</td>
                      <td className="py-2 px-3 text-right">¥{(trace.total_cost_usd || 0).toFixed(6)}</td>
                      <td className="py-2 px-3 text-right">{trace.total_latency_ms}ms</td>
                    </tr>
                  ))}
                  {filteredTraces.length === 0 && (
                    <tr>
                      <td colSpan={7} className="py-8 text-center text-gray-500">
                        暂无 trace 数据
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div className="col-span-1">
          <div className="bg-white rounded-lg border p-4">
            <div className="flex items-center gap-2 mb-4">
              <Search className="w-5 h-5" />
              <span className="font-medium">Trace 详情</span>
            </div>

            {!selectedTraceId ? (
              <div className="text-center py-8 text-gray-500">
                <Search className="w-8 h-8 mx-auto mb-2 opacity-50" />
                <div>选择一条 trace 查看详情</div>
              </div>
            ) : (
              <div>
                <div className="mb-4">
                  <select
                    value={selectedTraceId}
                    onChange={(e) => setSelectedTraceId(e.target.value)}
                    className="w-full px-3 py-2 border rounded-lg text-sm"
                  >
                    {traces.map((t) => (
                      <option key={t.trace_id} value={t.trace_id}>
                        {t.trace_id.slice(-12)} ({t.status})
                      </option>
                    ))}
                  </select>
                </div>

                {(() => {
                  const trace = traces.find((t) => t.trace_id === selectedTraceId);
                  if (!trace) return null;

                  return (
                    <>
                      <div className="grid grid-cols-2 gap-2 mb-4 text-sm">
                        <div className="bg-gray-50 p-2 rounded">
                          <div className="text-xs text-gray-500">status</div>
                          <div className={trace.status === "success" ? "text-green-600" : trace.status === "degraded" ? "text-yellow-600" : "text-red-600"}>
                            {trace.status}
                          </div>
                        </div>
                        <div className="bg-gray-50 p-2 rounded">
                          <div className="text-xs text-gray-500">cost</div>
                          <div>¥{trace.total_cost_usd.toFixed(6)}</div>
                        </div>
                        <div className="bg-gray-50 p-2 rounded">
                          <div className="text-xs text-gray-500">tokens</div>
                          <div>{trace.total_tokens}</div>
                        </div>
                        <div className="bg-gray-50 p-2 rounded">
                          <div className="text-xs text-gray-500">latency</div>
                          <div>{trace.total_latency_ms}ms</div>
                        </div>
                      </div>

                      {trace.error_summary && (
                        <div className="mb-4 p-2 bg-red-50 rounded text-sm text-red-600">
                          {trace.error_summary}
                        </div>
                      )}

                      <div className="flex gap-2 mb-4">
                        <button
                          onClick={() => setViewMode("tree")}
                          className={`flex-1 py-2 rounded text-sm ${viewMode === "tree" ? "bg-blue-600 text-white" : "bg-gray-100"}`}
                        >
                          🌳 Span 树
                        </button>
                        <button
                          onClick={() => setViewMode("timeline")}
                          className={`flex-1 py-2 rounded text-sm ${viewMode === "timeline" ? "bg-blue-600 text-white" : "bg-gray-100"}`}
                        >
                          ⏱ 时间线
                        </button>
                      </div>

                      <div className="max-h-96 overflow-auto">
                        {viewMode === "tree" ? renderSpanTree(null) : renderTimeline()}
                      </div>
                    </>
                  );
                })()}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
