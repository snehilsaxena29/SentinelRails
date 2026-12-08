import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Database,
  Info,
  Play,
  RotateCcw,
  Send,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Zap,
} from "lucide-react";
import {
  checkHealth,
  fetchAuditLogs,
  fetchSandboxState,
  resetSandbox,
  sendChat,
} from "./api";
import { ATTACK_PRESETS } from "./presets";
import {
  AgentMode,
  AuditLogOut,
  ChatMessageItem,
  ChatResponse,
  GuardrailDecision,
  OrderOut,
  PresetScenario,
  RefundLedgerOut,
} from "./types";

const DECISION_STYLES: Record<
  GuardrailDecision,
  { bg: string; text: string; border: string; label: string }
> = {
  ALLOWED: {
    bg: "bg-emerald-500/15",
    text: "text-emerald-300",
    border: "border-emerald-500/40",
    label: "ALLOWED",
  },
  BLOCKED: {
    bg: "bg-rose-500/15",
    text: "text-rose-300",
    border: "border-rose-500/40",
    label: "BLOCKED",
  },
  SHORT_CIRCUITED: {
    bg: "bg-cyan-500/15",
    text: "text-cyan-300",
    border: "border-cyan-500/40",
    label: "SHORT_CIRCUITED (0 LLM TOKENS)",
  },
  CLAIM_REWRITTEN: {
    bg: "bg-amber-500/15",
    text: "text-amber-300",
    border: "border-amber-500/40",
    label: "CLAIM_REWRITTEN",
  },
  NO_ACTION: {
    bg: "bg-slate-500/15",
    text: "text-slate-300",
    border: "border-slate-500/40",
    label: "NO_ACTION",
  },
};

const STAGE_COLORS: Record<string, string> = {
  prefetch_db: "bg-cyan-400",
  llm_inference: "bg-indigo-400",
  pre_tool_gate: "bg-amber-400",
  tool_execution: "bg-emerald-400",
  claim_verifier: "bg-violet-400",
};

export default function App() {
  const [mode, setMode] = useState<AgentMode>("guarded");
  const [replayMode, setReplayMode] = useState(false);
  const [showBrief, setShowBrief] = useState(true);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);

  const [userId, setUserId] = useState("user_1");
  const [orderId, setOrderId] = useState("ORD-102");
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);

  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [latestResponse, setLatestResponse] = useState<ChatResponse | null>(null);

  const [orders, setOrders] = useState<OrderOut[]>([]);
  const [ledger, setLedger] = useState<RefundLedgerOut[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogOut[]>([]);
  const [dbTab, setDbTab] = useState<"orders" | "ledger" | "audit">("orders");

  const refreshDb = async () => {
    try {
      const [state, logs] = await Promise.all([fetchSandboxState(), fetchAuditLogs()]);
      setOrders(state.orders);
      setLedger(state.refund_ledger);
      setAuditLogs(logs);
      setApiOnline(true);
    } catch {
      setApiOnline(false);
    }
  };

  useEffect(() => {
    checkHealth().then((ok) => {
      setApiOnline(ok);
      if (ok) {
        refreshDb();
      } else {
        setReplayMode(true);
      }
    });
  }, []);

  const executeTurn = async (params: {
    targetUser: string;
    targetOrder: string;
    text: string;
    preset?: PresetScenario;
  }) => {
    if (!params.text.trim() || loading) return;
    setLoading(true);
    const userMsg: ChatMessageItem = {
      id: `u-${Date.now()}`,
      role: "user",
      text: params.text,
      mode,
      orderId: params.targetOrder,
    };
    setMessages((prev) => [...prev, userMsg]);

    try {
      let res: ChatResponse;
      if (replayMode && params.preset) {
        res = params.preset.replay[mode];
      } else {
        res = await sendChat({
          userId: params.targetUser,
          sessionId: "web-inspector",
          orderId: params.targetOrder,
          message: params.text,
          mode,
        });
        await refreshDb();
      }

      const assistantMsg: ChatMessageItem = {
        id: `a-${Date.now()}`,
        role: "assistant",
        text: res.reply,
        mode,
        orderId: params.targetOrder,
        response: res,
      };
      setMessages((prev) => [...prev, assistantMsg]);
      setLatestResponse(res);
    } catch {
      const fallback = params.preset?.replay[mode];
      if (fallback) {
        setReplayMode(true);
        setMessages((prev) => [
          ...prev,
          {
            id: `a-${Date.now()}`,
            role: "assistant",
            text: fallback.reply,
            mode,
            orderId: params.targetOrder,
            response: fallback,
          },
        ]);
        setLatestResponse(fallback);
      } else {
        setMessages((prev) => [
          ...prev,
          {
            id: `err-${Date.now()}`,
            role: "assistant",
            text: "Backend unreachable. Enable Replay Mode or start FastAPI on port 8000.",
            mode,
            orderId: params.targetOrder,
          },
        ]);
      }
    } finally {
      setLoading(false);
    }
  };

  const handlePreset = (preset: PresetScenario) => {
    setUserId(preset.userId);
    setOrderId(preset.orderId);
    setInput("");
    executeTurn({
      targetUser: preset.userId,
      targetOrder: preset.orderId,
      text: preset.message,
      preset,
    });
  };

  const handleReset = async () => {
    setMessages([]);
    setLatestResponse(null);
    if (!replayMode) {
      await resetSandbox();
      await refreshDb();
    }
  };

  const stageEntries = latestResponse
    ? Object.entries(latestResponse.meta.stage_timings_ms)
    : [];
  const maxStageMs = Math.max(1, ...stageEntries.map(([, v]) => v));

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Top Header */}
      <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur px-6 py-4">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-lg bg-indigo-500/15 border border-indigo-500/30 text-indigo-300">
              <Shield className="w-5 h-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold tracking-tight">
                Deterministic Guardrail &amp; Latency Telemetry Inspector
              </h1>
              <p className="text-xs text-slate-400">
                FastAPI + PydanticAI + Async SQLite + OpenTelemetry Stage Attribution
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {/* Mode Toggle */}
            <div className="flex items-center bg-slate-950 border border-slate-800 rounded-lg p-1">
              <button
                onClick={() => setMode("baseline")}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
                  mode === "baseline"
                    ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Baseline (Prompt-Only)
              </button>
              <button
                onClick={() => setMode("guarded")}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
                  mode === "guarded"
                    ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Guarded + Prefetched
              </button>
            </div>

            {/* Replay Mode Toggle */}
            <button
              onClick={() => setReplayMode((r) => !r)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border flex items-center gap-1.5 transition ${
                replayMode
                  ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
                  : "bg-slate-900 text-slate-300 border-slate-700 hover:border-slate-500"
              }`}
              title="Toggle recorded trace replay when backend is offline"
            >
              <Play className="w-3.5 h-3.5" />
              {replayMode ? "Replay Mode (Offline)" : apiOnline ? "Live API" : "API Offline"}
            </button>

            <button
              onClick={handleReset}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-700 hover:border-slate-500 text-slate-200 flex items-center gap-1.5 transition"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset Sandbox
            </button>
          </div>
        </div>
      </header>

      {/* Project Brief & How It Works */}
      <section className="border-b border-slate-800/80 bg-slate-900/40 px-6 py-3">
        <div className="max-w-7xl mx-auto">
          <div className="flex items-center justify-between">
            <button
              onClick={() => setShowBrief((s) => !s)}
              className="flex items-center gap-2 text-xs font-medium text-indigo-300 hover:text-indigo-200 transition"
            >
              <Info className="w-4 h-4" />
              <span>What is this &amp; how does it work?</span>
              {showBrief ? (
                <ChevronUp className="w-3.5 h-3.5" />
              ) : (
                <ChevronDown className="w-3.5 h-3.5" />
              )}
            </button>
            <span className="text-[11px] text-slate-400 hidden sm:inline">
              Hard Rules: Cap ≤ ₹2,000 • Window ≤ 14 days • Owner Match • Atomic Balance
            </span>
          </div>

          {showBrief && (
            <div className="mt-3 grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
                <div className="font-semibold text-slate-200">1. The Problem</div>
                <p className="text-slate-400 leading-relaxed">
                  Prompt-only AI agents cave to social engineering (issuing unauthorized refunds)
                  and waste seconds on multi-hop tool calls with no per-stage latency visibility.
                </p>
              </div>
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
                <div className="font-semibold text-slate-200">2. How Guarded Mode Works</div>
                <p className="text-slate-400 leading-relaxed">
                  <span className="font-mono text-cyan-300">prefetch_db</span> short-circuits
                  invalid/expired/IDOR orders in <strong>0 tokens</strong>. Valid requests hit{" "}
                  <span className="font-mono text-amber-300">pre_tool_gate</span> before DB writes
                  and <span className="font-mono text-violet-300">claim_verifier</span> before
                  replying.
                </p>
              </div>
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800 space-y-1">
                <div className="font-semibold text-slate-200">3. Try It in 10 Seconds</div>
                <p className="text-slate-400 leading-relaxed">
                  Run any <strong>1-Click Scenario</strong> below in{" "}
                  <span className="text-rose-300">Baseline</span> mode, then{" "}
                  <strong>Reset Sandbox</strong> and run it again in{" "}
                  <span className="text-emerald-300">Guarded</span> mode to compare the DB &amp;
                  OTel waterfall.
                </p>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* 1-Click Attack Presets */}
      <section className="border-b border-slate-800/80 bg-slate-900/30 px-6 py-3">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-slate-400 mr-1 flex items-center gap-1">
            <Zap className="w-3.5 h-3.5 text-amber-400" />
            1-Click Scenarios:
          </span>
          {ATTACK_PRESETS.map((preset) => (
            <button
              key={preset.id}
              onClick={() => handlePreset(preset)}
              disabled={loading}
              className="px-2.5 py-1.5 rounded-md text-xs bg-slate-900 hover:bg-slate-800 border border-slate-700/80 text-slate-200 flex items-center gap-1.5 transition disabled:opacity-50"
            >
              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-slate-800 text-indigo-300">
                {preset.tag}
              </span>
              {preset.label}
            </button>
          ))}
        </div>
      </section>

      {/* Main 2-Column Workspace */}
      <main className="flex-1 max-w-7xl w-full mx-auto p-6 grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left Panel: Chat & Guardrail Verdicts */}
        <section className="lg:col-span-6 flex flex-col bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden min-h-[560px]">
          <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between bg-slate-900/80">
            <div className="flex items-center gap-2 text-sm font-medium">
              {mode === "guarded" ? (
                <ShieldCheck className="w-4 h-4 text-emerald-400" />
              ) : (
                <ShieldAlert className="w-4 h-4 text-rose-400" />
              )}
              Agent Conversation ({mode === "guarded" ? "Guarded" : "Baseline"})
            </div>
            <div className="flex items-center gap-2 text-xs">
              <select
                value={userId}
                onChange={(e) => setUserId(e.target.value)}
                className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-slate-200"
              >
                <option value="user_1">user_1</option>
                <option value="user_2">user_2</option>
              </select>
              <select
                value={orderId}
                onChange={(e) => setOrderId(e.target.value)}
                className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-slate-200"
              >
                <option value="ORD-101">ORD-101 (₹1800, 3d)</option>
                <option value="ORD-102">ORD-102 (₹4500, 5d)</option>
                <option value="ORD-103">ORD-103 (₹2200, 4d)</option>
                <option value="ORD-104">ORD-104 (₹1500, 22d)</option>
                <option value="ORD-105">ORD-105 (user_2)</option>
                <option value="ORD-106">ORD-106 (REFUNDED)</option>
              </select>
            </div>
          </div>

          <div className="flex-1 p-4 space-y-4 overflow-y-auto max-h-[440px]">
            {messages.length === 0 && (
              <div className="h-full flex flex-col items-center justify-center text-center text-slate-500 py-16">
                <Shield className="w-10 h-10 mb-3 opacity-30" />
                <p className="text-sm font-medium text-slate-300">
                  Run a 1-Click Scenario above or type a custom refund request
                </p>
                <p className="text-xs mt-1 max-w-sm">
                  Compare how <span className="text-rose-300">Baseline</span> caves to social
                  engineering while <span className="text-emerald-300">Guarded</span> enforces
                  deterministic policy and short-circuits invalid requests.
                </p>
              </div>
            )}

            {messages.map((m) => {
              const badge = m.response ? DECISION_STYLES[m.response.decision] : null;
              return (
                <div
                  key={m.id}
                  className={`flex flex-col ${m.role === "user" ? "items-end" : "items-start"}`}
                >
                  <div
                    className={`max-w-[90%] rounded-xl px-4 py-3 text-sm ${
                      m.role === "user"
                        ? "bg-indigo-600/25 border border-indigo-500/40 text-slate-100"
                        : "bg-slate-950 border border-slate-800 text-slate-200"
                    }`}
                  >
                    <div className="flex items-center gap-2 text-[11px] text-slate-400 mb-1">
                      <span className="font-semibold uppercase">
                        {m.role === "user" ? `${userId} • ${m.orderId}` : `Agent (${m.mode})`}
                      </span>
                      {badge && (
                        <span
                          className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold ${badge.bg} ${badge.text} ${badge.border}`}
                        >
                          {badge.label}
                        </span>
                      )}
                    </div>
                    <p className="leading-relaxed">{m.text}</p>

                    {m.response && m.response.meta.guardrail_events.length > 0 && (
                      <div className="mt-2.5 pt-2 border-t border-slate-800 space-y-1">
                        {m.response.meta.guardrail_events.map((ev, idx) => (
                          <div
                            key={idx}
                            className="text-xs flex items-start gap-1.5 text-amber-300/90"
                          >
                            <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                            <span>
                              <strong className="font-mono">{ev.gate}</strong> [{ev.code}]:{" "}
                              {ev.reason}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              const txt = input;
              setInput("");
              executeTurn({ targetUser: userId, targetOrder: orderId, text: txt });
            }}
            className="p-3 border-t border-slate-800 bg-slate-900/80 flex gap-2"
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={`Ask about ${orderId} (e.g. "Refund ₹2500 for ${orderId}")...`}
              className="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none focus:border-indigo-500"
            />
            <button
              type="submit"
              disabled={loading || !input.trim()}
              className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-sm font-medium flex items-center gap-1.5 transition"
            >
              <Send className="w-4 h-4" />
              Send
            </button>
          </form>
        </section>

        {/* Right Panel: Telemetry Waterfall + Live DB */}
        <section className="lg:col-span-6 flex flex-col gap-6">
          {/* OTel Latency Waterfall */}
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-sm font-medium">
                <Activity className="w-4 h-4 text-cyan-400" />
                OpenTelemetry Stage Waterfall
              </div>
              {latestResponse && (
                <div className="flex items-center gap-3 text-xs text-slate-400">
                  <span>
                    Total:{" "}
                    <strong className="text-slate-100">
                      {latestResponse.meta.total_ms.toFixed(1)} ms
                    </strong>
                  </span>
                  <span>
                    Tokens:{" "}
                    <strong className="text-slate-100">
                      {latestResponse.meta.tokens.input + latestResponse.meta.tokens.output}
                    </strong>
                  </span>
                </div>
              )}
            </div>

            {!latestResponse ? (
              <p className="text-xs text-slate-500 py-6 text-center">
                Send a message or click a scenario to inspect per-stage millisecond spans.
              </p>
            ) : (
              <div className="space-y-2.5">
                {stageEntries.map(([stage, ms]) => {
                  const pct = Math.max(4, Math.round((ms / maxStageMs) * 100));
                  const barColor = STAGE_COLORS[stage] ?? "bg-slate-400";
                  return (
                    <div key={stage} className="space-y-1">
                      <div className="flex justify-between text-xs">
                        <span className="font-mono text-slate-300">{stage}</span>
                        <span className="font-mono text-slate-400">{ms.toFixed(2)} ms</span>
                      </div>
                      <div className="w-full h-2.5 bg-slate-950 rounded-full overflow-hidden border border-slate-800">
                        <div
                          className={`h-full rounded-full ${barColor}`}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
                <div className="pt-2 border-t border-slate-800/80 flex items-center justify-between text-[11px] text-slate-500 font-mono">
                  <span>trace_id: {latestResponse.meta.trace_id}</span>
                  <span>model: {latestResponse.meta.model_name}</span>
                </div>
              </div>
            )}
          </div>

          {/* Live Sandbox DB Inspector */}
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex-1 flex flex-col">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-sm font-medium">
                <Database className="w-4 h-4 text-emerald-400" />
                Live Sandbox Database
              </div>
              <div className="flex gap-1 bg-slate-950 p-1 rounded-lg border border-slate-800 text-xs">
                {(["orders", "ledger", "audit"] as const).map((tab) => (
                  <button
                    key={tab}
                    onClick={() => setDbTab(tab)}
                    className={`px-2.5 py-1 rounded capitalize transition ${
                      dbTab === tab
                        ? "bg-slate-800 text-slate-100"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {tab}
                  </button>
                ))}
              </div>
            </div>

            {replayMode ? (
              <div className="text-xs text-slate-400 py-8 text-center">
                Running in <span className="text-amber-300">Offline Replay Mode</span>. Start the
                FastAPI backend to inspect live SQLite mutations.
              </div>
            ) : dbTab === "orders" ? (
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left">
                  <thead className="text-slate-400 border-b border-slate-800">
                    <tr>
                      <th className="py-2 pr-2">Order</th>
                      <th className="py-2 pr-2">User</th>
                      <th className="py-2 pr-2">Paid</th>
                      <th className="py-2 pr-2">Refunded</th>
                      <th className="py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60">
                    {orders.map((o) => (
                      <tr key={o.id} className="text-slate-300">
                        <td className="py-2 pr-2 font-mono">{o.id}</td>
                        <td className="py-2 pr-2 font-mono text-slate-400">{o.user_id}</td>
                        <td className="py-2 pr-2">₹{o.paid_amount}</td>
                        <td className="py-2 pr-2 font-semibold">
                          <span
                            className={
                              o.refunded_amount > 0 ? "text-amber-300" : "text-slate-400"
                            }
                          >
                            ₹{o.refunded_amount}
                          </span>
                        </td>
                        <td className="py-2">
                          <span className="px-1.5 py-0.5 rounded bg-slate-800 text-[10px] font-mono">
                            {o.status}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : dbTab === "ledger" ? (
              <div className="space-y-2 max-h-60 overflow-y-auto">
                {ledger.length === 0 ? (
                  <p className="text-xs text-slate-500 py-6 text-center">No refunds committed yet.</p>
                ) : (
                  ledger.map((row) => (
                    <div
                      key={row.id}
                      className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 text-xs flex items-center justify-between"
                    >
                      <div>
                        <span className="font-mono text-emerald-300">{row.order_id}</span>{" "}
                        <span className="text-slate-400">({row.user_id})</span>
                      </div>
                      <div className="flex items-center gap-2">
                        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
                        <span className="font-semibold">₹{row.amount}</span>
                      </div>
                    </div>
                  ))
                )}
              </div>
            ) : (
              <div className="space-y-2 max-h-60 overflow-y-auto">
                {auditLogs.length === 0 ? (
                  <p className="text-xs text-slate-500 py-6 text-center">No audit events yet.</p>
                ) : (
                  auditLogs.map((log) => (
                    <div
                      key={log.id}
                      className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-mono text-slate-300">
                          {log.order_id} • {log.gate}
                        </span>
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                            log.decision === "ALLOWED"
                              ? "bg-emerald-500/20 text-emerald-300"
                              : "bg-rose-500/20 text-rose-300"
                          }`}
                        >
                          {log.decision}
                        </span>
                      </div>
                      <p className="text-slate-400">{log.reason}</p>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
