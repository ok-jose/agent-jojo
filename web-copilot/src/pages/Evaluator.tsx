import { useState, useEffect, useCallback } from "react";
import { CheckCircle, XCircle, AlertTriangle, Settings, RefreshCw } from "lucide-react";

interface Check {
  id: string;
  ok: boolean;
  weight: number;
  detail: string;
}

interface EvaluationReport {
  score: number;
  passed: boolean;
  hard_failed: boolean;
  checks: Check[];
  suggestions: string[];
}

interface MockOutput {
  success: boolean;
  final_answer: string;
  steps: Record<string, unknown>[];
  error: string | null;
  degraded: boolean;
}

const PRESETS: Record<string, MockOutput> = {
  "完美答案": {
    success: true,
    final_answer: "FastAPI 是一个基于 Python 的现代 Web 框架，性能优秀，类型提示完善。",
    steps: [{ phase: "react", parsed: { action: "search", action_input: { q: "FastAPI" } } }],
    error: null,
    degraded: false,
  },
  "空答案": {
    success: false,
    final_answer: "",
    steps: [],
    error: "llm_timeout",
    degraded: false,
  },
  "不知道": {
    success: true,
    final_answer: "抱歉，我无法回答这个问题。",
    steps: [],
    error: null,
    degraded: false,
  },
  "触发降级": {
    success: true,
    final_answer: "降级到 ReAct 后得到的答案，逻辑通顺。",
    steps: [{ phase: "react" }],
    error: null,
    degraded: true,
  },
  "工具解析失败": {
    success: true,
    final_answer: "虽然工具解析有问题，但最终还是拼出了答案。",
    steps: [
      { phase: "react", parsed: { parse_error: "Action Input 不是合法 JSON" } },
      { phase: "react", parsed: { parse_error: "无法解析 Action Input" } },
      { phase: "react", parsed: { action: "ok" } },
    ],
    error: null,
    degraded: false,
  },
  "步骤数过多": {
    success: true,
    final_answer: "ok",
    steps: Array.from({ length: 50 }, (_, i) => ({ phase: "react", step: i })),
    error: null,
    degraded: false,
  },
};

const WEIGHTS: Record<string, { weight: number; desc: string }> = {
  answer_present: { weight: 25, desc: "答案非空" },
  answer_length: { weight: 10, desc: "长度合理" },
  no_error_phrase: { weight: 20, desc: "无失败信号" },
  step_count_ok: { weight: 10, desc: "步骤数正常" },
  tool_parse_ok: { weight: 15, desc: "工具解析 OK" },
  success_flag: { weight: 10, desc: "success=True" },
  degradation_pen: { weight: -10, desc: "降级惩罚" },
  fallback_pen: { weight: -25, desc: "fallback 惩罚" },
};

const API_BASE = "/api/v1";

export function Evaluator() {
  const [settings, setSettings] = useState<{
    enabled: boolean;
    pass_score: number;
    min_answer_length: number;
    max_answer_length: number;
    max_step_count: number;
  }>({
    enabled: true,
    pass_score: 60,
    min_answer_length: 10,
    max_answer_length: 10000,
    max_step_count: 20,
  });

  const [currentPreset, setCurrentPreset] = useState<string>("完美答案");
  const [customInput, setCustomInput] = useState<MockOutput>(PRESETS["完美答案"]);
  const [report, setReport] = useState<EvaluationReport | null>(null);
  const [batchResults, setBatchResults] = useState<Record<string, EvaluationReport> | null>(null);

  useEffect(() => {
    fetchSettings();
  }, []);

  useEffect(() => {
    if (settings.enabled) {
      evaluate(currentPreset === "自定义" ? customInput : PRESETS[currentPreset]);
    }
  }, [settings, currentPreset, customInput]);

  const fetchSettings = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/settings/evaluator`);
      const data = await res.json();
      setSettings(data);
    } catch (err) {
      console.error("Failed to fetch settings:", err);
    }
  }, []);

  const evaluate = useCallback(async (mock: MockOutput) => {
    try {
      const res = await fetch(`${API_BASE}/evaluator/evaluate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mock, config: settings }),
      });
      const data = await res.json();
      setReport(data);
    } catch (err) {
      console.error("Evaluation failed:", err);
    }
  }, [settings]);

  const runBatch = useCallback(async () => {
    const results: Record<string, EvaluationReport> = {};
    for (const [name, mock] of Object.entries(PRESETS)) {
      try {
        const res = await fetch(`${API_BASE}/evaluator/evaluate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mock, config: settings }),
        });
        const data = await res.json();
        results[name] = data;
      } catch (err) {
        console.error(`Batch evaluation failed for ${name}:`, err);
      }
    }
    setBatchResults(results);
  }, [settings]);

  const mock = currentPreset === "自定义" ? customInput : PRESETS[currentPreset];

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">📊 Evaluator 调试器</h1>
          <p className="text-gray-500 text-sm">构造 mock AgentResponse → 调 OutputEvaluator → 可视化各维度得分</p>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-6">
        <div className="col-span-1">
          <div className="bg-gray-50 rounded-lg p-4 mb-6">
            <div className="flex items-center gap-2 mb-3">
              <Settings className="w-5 h-5" />
              <span className="font-medium">阈值设置</span>
            </div>

            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <span className="text-sm">启用 Evaluator</span>
                <input
                  type="checkbox"
                  checked={settings.enabled}
                  onChange={(e) => setSettings((s) => ({ ...s, enabled: e.target.checked }))}
                />
              </div>

              <div>
                <label className="text-xs text-gray-500 mb-1 block">pass_score</label>
                <input
                  type="number"
                  min="0"
                  max="100"
                  value={settings.pass_score}
                  onChange={(e) => setSettings((s) => ({ ...s, pass_score: parseInt(e.target.value) || 60 }))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                />
              </div>

              <div>
                <label className="text-xs text-gray-500 mb-1 block">min_answer_length</label>
                <input
                  type="number"
                  min="0"
                  max="100"
                  value={settings.min_answer_length}
                  onChange={(e) => setSettings((s) => ({ ...s, min_answer_length: parseInt(e.target.value) || 10 }))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                />
              </div>

              <div>
                <label className="text-xs text-gray-500 mb-1 block">max_answer_length</label>
                <input
                  type="number"
                  min="100"
                  max="50000"
                  value={settings.max_answer_length}
                  onChange={(e) => setSettings((s) => ({ ...s, max_answer_length: parseInt(e.target.value) || 10000 }))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                />
              </div>

              <div>
                <label className="text-xs text-gray-500 mb-1 block">max_step_count</label>
                <input
                  type="number"
                  min="1"
                  max="200"
                  value={settings.max_step_count}
                  onChange={(e) => setSettings((s) => ({ ...s, max_step_count: parseInt(e.target.value) || 20 }))}
                  className="w-full px-3 py-2 border rounded-lg text-sm"
                />
              </div>
            </div>
          </div>

          <div className="bg-gray-50 rounded-lg p-4">
            <div className="font-medium mb-3">8 维权重分布</div>
            <div className="space-y-2">
              {Object.entries(WEIGHTS).map(([cid, info]) => {
                const barPct = Math.max(0, Math.min(100, (info.weight + 25) * 2));
                return (
                  <div key={cid} className="text-xs">
                    <div className="flex items-center justify-between mb-1">
                      <span>{info.desc}</span>
                      <span className={`font-medium ${info.weight >= 0 ? "text-green-600" : "text-red-600"}`}>
                        {info.weight > 0 ? "+" : ""}{info.weight}
                      </span>
                    </div>
                    <div className="h-2 bg-gray-200 rounded-full overflow-hidden">
                      <div
                        className={`h-full ${info.weight >= 0 ? "bg-green-500" : "bg-red-500"}`}
                        style={{ width: `${barPct}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>

        <div className="col-span-2">
          <div className="bg-white rounded-lg border p-4 mb-6">
            <div className="font-medium mb-4">1️⃣ 构造 Mock AgentResponse</div>

            <select
              value={currentPreset}
              onChange={(e) => setCurrentPreset(e.target.value)}
              className="w-full px-3 py-2 border rounded-lg text-sm mb-4"
            >
              <option value="自定义">（自定义）</option>
              {Object.keys(PRESETS).map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>

            {currentPreset === "自定义" ? (
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="text-xs text-gray-500 mb-1 block">final_answer</label>
                  <textarea
                    value={customInput.final_answer}
                    onChange={(e) => setCustomInput((c) => ({ ...c, final_answer: e.target.value }))}
                    className="w-full px-3 py-2 border rounded-lg text-sm resize-none"
                    rows={4}
                  />
                </div>
                <div className="space-y-4">
                  <div className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={customInput.success}
                      onChange={(e) => setCustomInput((c) => ({ ...c, success: e.target.checked }))}
                    />
                    <span className="text-sm">success</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={customInput.degraded}
                      onChange={(e) => setCustomInput((c) => ({ ...c, degraded: e.target.checked }))}
                    />
                    <span className="text-sm">degraded</span>
                  </div>
                  <div>
                    <label className="text-xs text-gray-500 mb-1 block">error</label>
                    <input
                      type="text"
                      value={customInput.error || ""}
                      onChange={(e) => setCustomInput((c) => ({ ...c, error: e.target.value || null }))}
                      className="w-full px-3 py-2 border rounded-lg text-sm"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-gray-500 mb-1 block">步骤数</label>
                    <input
                      type="number"
                      min="0"
                      max="200"
                      value={customInput.steps.length}
                      onChange={(e) => {
                        const count = parseInt(e.target.value) || 0;
                        const steps = Array.from({ length: count }, (_, i) => ({ phase: "react", step: i }));
                        setCustomInput((c) => ({ ...c, steps }));
                      }}
                      className="w-full px-3 py-2 border rounded-lg text-sm"
                    />
                  </div>
                </div>
              </div>
            ) : (
              <div className="bg-gray-50 rounded-lg p-4">
                <div className="text-sm mb-2">final_answer:</div>
                <div className="text-gray-700">{mock.final_answer}</div>
                <div className="mt-2 text-sm">
                  success={mock.success} · degraded={mock.degraded} · error={mock.error || "null"} · steps={mock.steps.length}
                </div>
              </div>
            )}
          </div>

          <div className="bg-white rounded-lg border p-4 mb-6">
            <div className="font-medium mb-4">2️⃣ 评估结果</div>

            {!settings.enabled ? (
              <div className="text-center py-8 text-gray-500">Evaluator 已禁用</div>
            ) : report ? (
              <>
                <div className="grid grid-cols-4 gap-4 mb-4">
                  <div className="bg-gray-50 rounded-lg p-4 text-center">
                    <div className="text-3xl font-bold">{report.score}</div>
                    <div className="text-xs text-gray-500">Score / 100</div>
                  </div>
                  <div className={`rounded-lg p-4 text-center ${report.passed ? "bg-green-50" : "bg-red-50"}`}>
                    {report.passed ? <CheckCircle className="w-8 h-8 mx-auto text-green-600" /> : <XCircle className="w-8 h-8 mx-auto text-red-600" />}
                    <div className="text-xs text-gray-500">Passed</div>
                  </div>
                  <div className={`rounded-lg p-4 text-center ${report.hard_failed ? "bg-red-50" : "bg-green-50"}`}>
                    {report.hard_failed ? <AlertTriangle className="w-8 h-8 mx-auto text-red-600" /> : <CheckCircle className="w-8 h-8 mx-auto text-green-600" />}
                    <div className="text-xs text-gray-500">Hard Failed</div>
                  </div>
                  <div className="bg-gray-50 rounded-lg p-4 text-center">
                    <div className="text-2xl font-bold">
                      {report.checks.filter((c) => c.ok).length}/{report.checks.length}
                    </div>
                    <div className="text-xs text-gray-500">检查项通过</div>
                  </div>
                </div>

                <div className="mb-4">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm">综合分进度</span>
                    <span className="text-sm">{report.score}/100</span>
                  </div>
                  <div className="h-3 bg-gray-200 rounded-full overflow-hidden">
                    <div
                      className={`h-full ${report.score >= settings.pass_score ? "bg-green-500" : "bg-red-500"}`}
                      style={{ width: `${report.score}%` }}
                    />
                  </div>
                </div>

                <div className="mb-4">
                  <div className="text-sm font-medium mb-2">各维度检查明细</div>
                  <div className="space-y-2">
                    {report.checks.map((c) => (
                      <div key={c.id} className={`flex items-start gap-2 p-2 rounded ${c.ok ? "bg-green-50" : "bg-red-50"}`}>
                        {c.ok ? <CheckCircle className="w-4 h-4 text-green-600 flex-shrink-0 mt-0.5" /> : <XCircle className="w-4 h-4 text-red-600 flex-shrink-0 mt-0.5" />}
                        <div className="flex-1">
                          <div className="text-sm font-medium">{c.id}</div>
                          <div className="text-xs text-gray-600">{c.detail}</div>
                        </div>
                        <span className={`text-xs font-medium ${c.weight >= 0 ? "text-green-600" : "text-red-600"}`}>
                          {c.weight > 0 ? "+" : ""}{c.weight}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

                {report.suggestions.length > 0 && (
                  <div>
                    <div className="text-sm font-medium mb-2">改进建议</div>
                    <ul className="text-sm space-y-1">
                      {report.suggestions.map((s, i) => (
                        <li key={i}>- 💡 {s}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            ) : (
              <div className="text-center py-8 text-gray-500">评估中...</div>
            )}
          </div>

          <div className="bg-white rounded-lg border p-4">
            <div className="flex items-center justify-between mb-4">
              <span className="font-medium">3️⃣ 批量对比</span>
              <button
                onClick={runBatch}
                className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 flex items-center gap-2"
              >
                <RefreshCw className="w-4 h-4" /> 重新计算
              </button>
            </div>

            {batchResults ? (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b">
                      <th className="text-left py-2 px-3">预设</th>
                      <th className="text-center py-2 px-3">分数</th>
                      <th className="text-center py-2 px-3">通过</th>
                      <th className="text-center py-2 px-3">硬失败</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(batchResults).map(([name, r]) => (
                      <tr key={name} className="border-b">
                        <td className="py-2 px-3">{name}</td>
                        <td className="py-2 px-3 text-center">
                          <div className="flex items-center gap-2 justify-center">
                            <div className="w-20 h-2 bg-gray-200 rounded-full overflow-hidden">
                              <div
                                className={`h-full ${r.score >= settings.pass_score ? "bg-green-500" : "bg-red-500"}`}
                                style={{ width: `${r.score}%` }}
                              />
                            </div>
                            <span>{r.score}</span>
                          </div>
                        </td>
                        <td className="py-2 px-3 text-center">
                          {r.passed ? <CheckCircle className="w-4 h-4 text-green-600 mx-auto" /> : <XCircle className="w-4 h-4 text-red-600 mx-auto" />}
                        </td>
                        <td className="py-2 px-3 text-center">
                          {r.hard_failed ? <AlertTriangle className="w-4 h-4 text-red-600 mx-auto" /> : <CheckCircle className="w-4 h-4 text-green-600 mx-auto" />}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="text-center py-8 text-gray-500">点击"重新计算"运行批量评估</div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
