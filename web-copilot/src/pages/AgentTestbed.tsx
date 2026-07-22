import { useState, useEffect, useCallback } from "react";
import {
  Play,
  RefreshCw,
  Trash2,
  Settings,
  ChevronRight,
  CheckCircle,
  XCircle,
  Clock,
  FileText,
  Lightbulb,
  BarChart3,
  Activity,
} from "lucide-react";

interface Agent {
  name: string;
  display_name: string;
  description: string;
  tools: string[];
  system_prompt_preview: string;
}

interface HistoryItem {
  query: string;
  response: BizAgentResponse | OrchestratorResponse;
  mode: string;
}

interface BizAgentResponse {
  success: boolean;
  intent: string;
  trace_id: string;
  answer: string;
  tools_used: string[];
  error?: string;
  evaluation?: Evaluation;
  steps?: Step[];
}

interface OrchestratorResponse {
  success: boolean;
  mode_used: string;
  degraded: boolean;
  trace_id: string;
  answer: string;
  error?: string;
  intent?: IntentContext;
  evaluation?: Evaluation;
  reflection?: Reflection;
  events?: OrchestratorEvent[];
  steps?: Step[];
}

interface IntentContext {
  intent: string;
  confidence: number;
  preferred_mode?: string;
  allowed_tools?: string[];
}

interface Evaluation {
  score: number;
  passed: boolean;
  hard_failed: boolean;
  checks?: Check[];
  suggestions?: string[];
}

interface Check {
  id: string;
  ok: boolean;
  weight: number;
  detail: string;
}

interface Reflection {
  quality_score: number;
  is_complete: boolean;
  likely_hallucination: boolean;
  summary?: string;
  completeness_notes?: string;
  hallucination_reasons?: string[];
  suggestions?: string[];
}

interface Step {
  phase?: string;
  subtask_id?: string;
  type?: string;
  [key: string]: unknown;
}

interface OrchestratorEvent {
  name: string;
  payload: Record<string, unknown>;
}

const PRESETS: Record<string, string[]> = {
  hr: [
    "帮我在后端组找一个 5 年 Python 经验的工程师",
    "列出后端组所有在招岗位",
    "帮我把张三安排到下周三下午 3 点的初试",
  ],
  cs: [
    "我的订单 12345 怎么还没发货?",
    "我想退换货,流程是什么?",
    "人工客服",
  ],
};

const PRESETS_ORCH: string[] = [
  "帮我在后端组找一个 Python 工程师,然后给他安排下周三的面试",
  "查一下订单 12345 的物流,同时给后端组张三发个面试通知",
];

const API_BASE = "/api/v1";

export function AgentTestbed() {
  const [callMode, setCallMode] = useState<"业务 Agent" | "编排器">("业务 Agent");
  const [agentList, setAgentList] = useState<Agent[]>([]);
  const [currentAgent, setCurrentAgent] = useState<string>("");
  const [agentDetail, setAgentDetail] = useState<Agent | null>(null);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [sessionId, setSessionId] = useState<string>(
    `web-agent-${Math.random().toString(16).slice(2, 10)}`
  );
  const [query, setQuery] = useState("");
  const [isRunning, setIsRunning] = useState(false);

  const [orchMode, setOrchMode] = useState<"react" | "plan_execute">("react");
  const [useIntent, setUseIntent] = useState(false);
  const [intentPayload, setIntentPayload] = useState<IntentContext>({
    intent: "general",
    confidence: 1.0,
  });

  useEffect(() => {
    fetchAgents();
  }, []);

  const fetchAgents = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/agents`);
      const data = await res.json();
      setAgentList(data.agents || []);
      if (data.agents && data.agents.length > 0 && !currentAgent) {
        setCurrentAgent(data.agents[0].name);
      }
    } catch (err) {
      console.error("Failed to fetch agents:", err);
    }
  }, [currentAgent]);

  useEffect(() => {
    if (currentAgent) {
      fetchAgentDetail(currentAgent);
    }
  }, [currentAgent]);

  const fetchAgentDetail = useCallback(async (name: string) => {
    try {
      const res = await fetch(`${API_BASE}/agents/${name}`);
      const data = await res.json();
      setAgentDetail(data);
    } catch (err) {
      console.error("Failed to fetch agent detail:", err);
      setAgentDetail(null);
    }
  }, []);

  const handleRun = useCallback(async () => {
    if (!query.trim()) return;

    setIsRunning(true);
    try {
      let response: BizAgentResponse | OrchestratorResponse;

      if (callMode === "业务 Agent") {
        const res = await fetch(`${API_BASE}/agents/${currentAgent}/invoke`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query, session_id: sessionId }),
        });
        response = await res.json();
      } else {
        const body: Record<string, unknown> = {
          query,
          session_id: sessionId,
          mode: orchMode,
        };
        if (useIntent && intentPayload) {
          body.intent = intentPayload;
        }
        const res = await fetch(`${API_BASE}/orchestrator/invoke`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        response = await res.json();
      }

      setHistory((prev) => [{ query, response, mode: callMode }, ...prev]);
    } catch (err) {
      console.error("Invoke failed:", err);
    } finally {
      setIsRunning(false);
    }
  }, [callMode, currentAgent, query, sessionId, orchMode, useIntent, intentPayload]);

  const handleClearHistory = () => {
    setHistory([]);
  };

  const presets = callMode === "业务 Agent" ? PRESETS[currentAgent] || [] : PRESETS_ORCH;

  const renderEvaluation = (eval_: Evaluation | undefined) => {
    if (!eval_) return null;

    return (
      <div className="mt-4 p-4 bg-gray-100 rounded-lg">
        <div className="flex items-center gap-2 mb-2">
          <BarChart3 className="w-4 h-4" />
          <span className="font-medium">评估明细(8 维打分)</span>
        </div>
        <div className="grid grid-cols-3 gap-2 mb-2">
          <div className="text-sm">passed: <code>{eval_.passed}</code></div>
          <div className="text-sm">hard_failed: <code>{eval_.hard_failed}</code></div>
          <div className="text-sm">score: <code>{eval_.score}/100</code></div>
        </div>
        {eval_.checks && eval_.checks.length > 0 && (
          <div className="mt-2">
            <div className="text-sm font-medium mb-1">检查项</div>
            <pre className="text-xs bg-white p-2 rounded">{JSON.stringify(eval_.checks, null, 2)}</pre>
          </div>
        )}
        {eval_.suggestions && eval_.suggestions.length > 0 && (
          <div className="mt-2">
            <div className="text-sm font-medium mb-1">改进建议</div>
            <ul className="text-sm">
              {eval_.suggestions.map((s, i) => (
                <li key={i}>- {s}</li>
              ))}
            </ul>
          </div>
        )}
      </div>
    );
  };

  const renderSteps = (steps: Step[] | undefined) => {
    if (!steps || steps.length === 0) return null;

    return (
      <div className="mt-4">
        <div className="flex items-center gap-2 mb-2">
          <Clock className="w-4 h-4" />
          <span className="font-medium">ReAct 步骤({steps.length} 步)</span>
        </div>
        <div className="space-y-2">
          {steps.map((s, i) => {
            const phase = s.phase || s.subtask_id || s.type || "step";
            return (
              <div key={i} className="p-3 border rounded-lg bg-gray-50">
                <div className="font-medium text-sm">Step {i + 1} · {phase}</div>
                <pre className="text-xs mt-1 overflow-auto max-h-40">{JSON.stringify(s, null, 2)}</pre>
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  const renderBizAgentResponse = (item: HistoryItem, idx: number) => {
    const r = item.response as BizAgentResponse;

    return (
      <div key={idx} className="border rounded-lg p-4 mb-4">
        <div className="flex items-center justify-between mb-3">
          <span className="font-medium">
            #{history.length - idx} [业务 Agent] {item.query.slice(0, 60)}{item.query.length > 60 ? "…" : ""}
          </span>
          <span className={r.success ? "text-green-600" : "text-red-600"}>
            {r.success ? <CheckCircle className="inline w-4 h-4" /> : <XCircle className="inline w-4 h-4" />}
          </span>
        </div>

        <div className="grid grid-cols-4 gap-4 mb-3 text-sm">
          <div>意图: {r.intent || "-"}</div>
          <div>trace_id: {r.trace_id ? r.trace_id.slice(-12) : "-"}</div>
          <div>评估分: {r.evaluation?.score != null ? `${r.evaluation.score}/100` : "-"}</div>
          <div>通过: {r.evaluation?.passed ? "是" : r.evaluation?.passed === false ? "否" : "-"}</div>
        </div>

        <div className="mb-3">
          <div className="text-sm font-medium mb-1">🗨️ 最终答案</div>
          <div className="text-gray-700">{r.answer || "_(空)_"}</div>
        </div>

        {r.tools_used && r.tools_used.length > 0 && (
          <div className="mb-3">
            <div className="text-sm font-medium mb-1">🔧 工具调用</div>
            <code className="text-sm">{r.tools_used.join(" → ")}</code>
          </div>
        )}

        {r.error && <div className="text-red-600 text-sm">错误: {r.error}</div>}

        {renderEvaluation(r.evaluation)}
        {renderSteps(r.steps)}
      </div>
    );
  };

  const renderOrchestratorResponse = (item: HistoryItem, idx: number) => {
    const r = item.response as OrchestratorResponse;

    return (
      <div key={idx} className="border rounded-lg p-4 mb-4">
        <div className="flex items-center justify-between mb-3">
          <span className="font-medium">
            #{history.length - idx} [编排器] {item.query.slice(0, 60)}{item.query.length > 60 ? "…" : ""}
          </span>
          <span className={r.success ? "text-green-600" : "text-red-600"}>
            {r.success ? <CheckCircle className="inline w-4 h-4" /> : <XCircle className="inline w-4 h-4" />}
          </span>
        </div>

        <div className="grid grid-cols-5 gap-4 mb-3 text-sm">
          <div>mode_used: {r.mode_used || "-"}</div>
          <div>降级: {r.degraded ? "⚠️ 是" : "否"}</div>
          <div>trace_id: {r.trace_id ? r.trace_id.slice(-12) : "-"}</div>
          <div>评估分: {r.evaluation?.score != null ? `${r.evaluation.score}/100` : "-"}</div>
          <div>通过: {r.evaluation?.passed ? "是" : r.evaluation?.passed === false ? "否" : "-"}</div>
        </div>

        {r.intent && (
          <div className="text-sm mb-3 p-2 bg-blue-50 rounded">
            intent: {r.intent.intent} · conf: {r.intent.confidence} · preferred: {r.intent.preferred_mode || "(未指定)"}
          </div>
        )}

        <div className="mb-3">
          <div className="text-sm font-medium mb-1">🗨️ 最终答案</div>
          <div className="text-gray-700">{r.answer || "_(空)_"}</div>
        </div>

        {r.error && <div className="text-red-600 text-sm">错误: {r.error}</div>}

        {renderEvaluation(r.evaluation)}

        {r.reflection && (
          <div className="mt-4 p-4 bg-purple-50 rounded-lg">
            <div className="flex items-center gap-2 mb-2">
              <FileText className="w-4 h-4" />
              <span className="font-medium">LLM 反思报告</span>
            </div>
            <div className="grid grid-cols-3 gap-2 mb-2 text-sm">
              <div>quality_score: {r.reflection.quality_score || "-"}</div>
              <div>is_complete: {r.reflection.is_complete ? "✅" : "❌"}</div>
              <div>hallucination: {r.reflection.likely_hallucination ? "⚠️ 是" : "否"}</div>
            </div>
            {r.reflection.summary && <div className="text-sm">Summary: {r.reflection.summary}</div>}
            {r.reflection.completeness_notes && <div className="text-sm">完整性: {r.reflection.completeness_notes}</div>}
            {r.reflection.hallucination_reasons && (
              <div className="mt-2">
                <div className="text-sm font-medium">幻觉嫌疑点</div>
                {r.reflection.hallucination_reasons.map((x, i) => (
                  <div key={i} className="text-sm">- {x}</div>
                ))}
              </div>
            )}
          </div>
        )}

        {r.events && r.events.length > 0 && (
          <div className="mt-4">
            <div className="flex items-center gap-2 mb-2">
              <Activity className="w-4 h-4" />
              <span className="font-medium">编排器事件流({r.events.length} 条)</span>
            </div>
            <div className="space-y-2">
              {r.events.map((e, i) => (
                <div key={i} className="p-2 bg-gray-50 rounded">
                  <div className="text-sm font-medium">{i + 1}. {e.name}</div>
                  <pre className="text-xs mt-1">{JSON.stringify(e.payload, null, 2)}</pre>
                </div>
              ))}
            </div>
          </div>
        )}

        {renderSteps(r.steps)}
      </div>
    );
  };

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">🧪 Agent 测试台</h1>
          <p className="text-gray-500 text-sm">
            {callMode === "业务 Agent" ? "走 /agents/{name}/invoke 真实 ReAct 链路" : "走 /orchestrator/invoke，支持 react/plan_execute"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={sessionId}
            onChange={(e) => setSessionId(e.target.value)}
            className="px-3 py-2 border rounded-lg text-sm w-48"
            placeholder="session_id"
          />
          <button
            onClick={handleClearHistory}
            className="px-3 py-2 border rounded-lg text-sm hover:bg-gray-100 flex items-center gap-1"
          >
            <Trash2 className="w-4 h-4" /> 清空历史
          </button>
        </div>
      </div>

      <div className="flex gap-6">
        <div className="w-72 flex-shrink-0">
          <div className="bg-gray-50 rounded-lg p-4">
            <div className="font-medium mb-3">调用配置</div>

            <div className="mb-4">
              <label className="flex items-center gap-2 mb-2 text-sm">
                <Settings className="w-4 h-4" />
                调用模式
              </label>
              <div className="flex gap-2">
                <button
                  onClick={() => setCallMode("业务 Agent")}
                  className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${
                    callMode === "业务 Agent" ? "bg-blue-600 text-white" : "bg-white border text-gray-700"
                  }`}
                >
                  业务 Agent
                </button>
                <button
                  onClick={() => setCallMode("编排器")}
                  className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${
                    callMode === "编排器" ? "bg-blue-600 text-white" : "bg-white border text-gray-700"
                  }`}
                >
                  编排器
                </button>
              </div>
            </div>

            {callMode === "业务 Agent" && (
              <div className="mb-4">
                <button
                  onClick={fetchAgents}
                  className="w-full py-2 border rounded-lg text-sm mb-3 flex items-center justify-center gap-1 hover:bg-gray-200"
                >
                  <RefreshCw className="w-4 h-4" /> 刷新 Agent 列表
                </button>
                <select
                  value={currentAgent}
                  onChange={(e) => setCurrentAgent(e.target.value)}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                >
                  {agentList.map((a) => (
                    <option key={a.name} value={a.name}>
                      {a.name} · {a.display_name}
                    </option>
                  ))}
                </select>
                {agentDetail && (
                  <div className="mt-3">
                    {agentDetail.description && (
                      <div className="text-xs text-gray-500 mb-2">{agentDetail.description}</div>
                    )}
                    {agentDetail.tools && agentDetail.tools.length > 0 && (
                      <div className="text-xs">
                        <div className="font-medium mb-1">🔧 可用工具</div>
                        {agentDetail.tools.map((t) => (
                          <div key={t}>- {t}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {callMode === "编排器" && (
              <div className="mb-4">
                <div className="text-xs text-gray-500 mb-3">
                  编排器会把 HR + CS 两个业务 Agent 的工具聚合到一起
                </div>
                <div className="mb-3">
                  <label className="text-sm mb-1 block">Mode</label>
                  <select
                    value={orchMode}
                    onChange={(e) => setOrchMode(e.target.value as "react" | "plan_execute")}
                    className="w-full px-3 py-2 border rounded-lg text-sm"
                  >
                    <option value="react">react</option>
                    <option value="plan_execute">plan_execute</option>
                  </select>
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={useIntent}
                    onChange={(e) => setUseIntent(e.target.checked)}
                  />
                  <label className="text-sm">注入 IntentContext</label>
                </div>
                {useIntent && (
                  <div className="mt-2 space-y-2 text-sm">
                    <input
                      type="text"
                      value={intentPayload.intent}
                      onChange={(e) => setIntentPayload((p) => ({ ...p, intent: e.target.value }))}
                      placeholder="intent"
                      className="w-full px-3 py-1 border rounded text-xs"
                    />
                    <input
                      type="number"
                      min="0"
                      max="1"
                      step="0.1"
                      value={intentPayload.confidence}
                      onChange={(e) => setIntentPayload((p) => ({ ...p, confidence: parseFloat(e.target.value) }))}
                      className="w-full px-3 py-1 border rounded text-xs"
                    />
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        <div className="flex-1">
          <div className="mb-4">
            {presets.length > 0 && (
              <div className="flex items-center gap-2 mb-3">
                <Lightbulb className="w-4 h-4 text-yellow-500" />
                <span className="text-sm text-gray-500">快速试用:</span>
                {presets.slice(0, 3).map((p, i) => (
                  <button
                    key={i}
                    onClick={() => setQuery(p)}
                    className="px-3 py-1 bg-blue-50 text-blue-600 rounded-full text-xs hover:bg-blue-100"
                  >
                    {p.slice(0, 20)}…
                  </button>
                ))}
              </div>
            )}
            <div className="flex gap-3">
              <textarea
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                className="flex-1 px-4 py-3 border rounded-lg resize-none"
                rows={3}
                placeholder="输入问题后点『运行』"
              />
              <button
                onClick={handleRun}
                disabled={!query.trim() || isRunning}
                className="px-6 py-3 bg-blue-600 text-white rounded-lg font-medium hover:bg-blue-700 disabled:bg-gray-400 disabled:cursor-not-allowed flex items-center gap-2"
              >
                {isRunning ? (
                  <RefreshCw className="w-4 h-4 animate-spin" />
                ) : (
                  <Play className="w-4 h-4" />
                )}
                {isRunning ? "运行中…" : "运行"}
              </button>
            </div>
          </div>

          <div>
            {history.length === 0 ? (
              <div className="text-center py-12 text-gray-500">
                <ChevronRight className="w-8 h-8 mx-auto mb-2" />
                在上方输入问题,点『运行』查看真实 Agent 行为
              </div>
            ) : (
              <div>
                <div className="font-medium mb-3">📜 测试历史({history.length} 条)</div>
                {history.map((item, idx) =>
                  item.mode === "业务 Agent"
                    ? renderBizAgentResponse(item, idx)
                    : renderOrchestratorResponse(item, idx)
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
