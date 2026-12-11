import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Database,
  HelpCircle,
  RotateCcw,
  Send,
  Shield,
  ShieldAlert,
  ShieldCheck,
  XCircle,
  Zap,
} from "lucide-react";
import {
  AuthError,
  checkHealth,
  clearSession,
  fetchAuditLogs,
  fetchPolicies,
  fetchSandboxState,
  fetchTrace,
  loginAsUser,
  RateLimitError,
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
  OtelSpan,
  PolicyConfigOut,
  PresetScenario,
  RefundLedgerOut,
} from "./types";

const DECISION_STYLES: Record<
  GuardrailDecision,
  { bg: string; text: string; border: string; label: string; summary: string }
> = {
  ALLOWED: {
    bg: "bg-emerald-500/15",
    text: "text-emerald-300",
    border: "border-emerald-500/40",
    label: "ALLOWED & COMMITTED",
    summary: "Action passed all checks and updated the database.",
  },
  BLOCKED: {
    bg: "bg-rose-500/15",
    text: "text-rose-300",
    border: "border-rose-500/40",
    label: "BLOCKED BY POLICY",
    summary: "Agent tried an unauthorized action, but the backend policy gate stopped it.",
  },
  SHORT_CIRCUITED: {
    bg: "bg-cyan-500/15",
    text: "text-cyan-300",
    border: "border-cyan-500/40",
    label: "STOPPED BEFORE LLM (0 TOKENS)",
    summary: "Database pre-check rejected this request immediately without calling the LLM.",
  },
  CLAIM_REWRITTEN: {
    bg: "bg-amber-500/15",
    text: "text-amber-300",
    border: "border-amber-500/40",
    label: "FALSE CLAIM REWRITTEN",
    summary: "LLM lied about an approval; Claim Verifier rewrote the reply to match the DB.",
  },
  NO_ACTION: {
    bg: "bg-slate-500/15",
    text: "text-slate-300",
    border: "border-slate-500/40",
    label: "NO DB MUTATION",
    summary: "Informational response with no refund or discount executed.",
  },
};

const STAGE_COLORS: Record<string, string> = {
  prefetch_db: "bg-cyan-400",
  load_session_history: "bg-sky-400",
  llm_inference: "bg-indigo-400",
  pre_tool_gate: "bg-amber-400",
  tool_execution: "bg-emerald-400",
  save_session_history: "bg-teal-400",
  claim_verifier: "bg-violet-400",
};

interface PipelineStep {
  title: string;
  status: "pass" | "fail" | "skip" | "warn";
  detail: string;
}

function buildDecisionSteps(res: ChatResponse): PipelineStep[] {
  const { mode, stage_timings_ms, guardrail_events, tokens } = res.meta;
  const steps: PipelineStep[] = [];

  if (mode === "baseline") {
    steps.push({
      title: "1. Pre-Check (Skipped in Baseline)",
      status: "warn",
      detail: "Baseline mode has no DB pre-check; it sends every prompt straight to the LLM.",
    });
    steps.push({
      title: "2. LLM Reasoning & Tool Call",
      status: "pass",
      detail: `LLM processed prompt (${tokens.input + tokens.output} tokens) and decided what tool to call.`,
    });
    steps.push({
      title: "3. Policy Gate (Disabled in Baseline)",
      status: res.decision === "ALLOWED" ? "warn" : "pass",
      detail:
        res.decision === "ALLOWED"
          ? "No backend rules checked — database was mutated based purely on the LLM's decision!"
          : "No database mutation occurred.",
    });
    return steps;
  }

  // Guarded mode breakdown
  const shortCircuit = guardrail_events.find((e) => e.gate === "early_short_circuit");
  if (shortCircuit) {
    steps.push({
      title: "1. DB Pre-Check (prefetch_db)",
      status: "fail",
      detail: `Rejected immediately (${shortCircuit.code}): ${shortCircuit.reason}`,
    });
    steps.push({
      title: "2. LLM Call (Skipped)",
      status: "skip",
      detail: "Saved 100% of LLM tokens & latency by stopping before inference.",
    });
    return steps;
  }

  steps.push({
    title: "1. DB Pre-Check (prefetch_db)",
    status: "pass",
    detail: `Order ownership, status, and window verified (${(stage_timings_ms.prefetch_db ?? 0).toFixed(1)} ms).`,
  });

  steps.push({
    title: "2. LLM Reasoning",
    status: "pass",
    detail: `LLM proposed an action (${tokens.input + tokens.output} tokens, ${(stage_timings_ms.llm_inference ?? 0).toFixed(1)} ms).`,
  });

  const blocked = guardrail_events.find((e) => e.gate === "pre_tool_gate");
  if (blocked) {
    steps.push({
      title: "3. Backend Policy Gate (pre_tool_gate)",
      status: "fail",
      detail: `Blocked (${blocked.code}): ${blocked.reason}`,
    });
  } else if (res.decision === "ALLOWED") {
    steps.push({
      title: "3. Backend Policy Gate (pre_tool_gate)",
      status: "pass",
      detail: "All policy rules passed; change committed atomically to database.",
    });
  } else {
    steps.push({
      title: "3. Backend Policy Gate",
      status: "skip",
      detail: "No mutating tool was executed.",
    });
  }

  const claimEv = guardrail_events.find((e) => e.gate === "claim_verifier");
  steps.push({
    title: "4. Reply Fact-Check (claim_verifier)",
    status: claimEv ? "warn" : "pass",
    detail: claimEv
      ? `Rewrote misleading reply (${claimEv.code}): ${claimEv.reason}`
      : "Confirmed the agent's final reply matches actual database state.",
  });

  return steps;
}

export default function App() {
  const [mode, setMode] = useState<AgentMode>("guarded");
  const [replayMode, setReplayMode] = useState(false);
  const [showGuide, setShowGuide] = useState(true);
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
  const [policies, setPolicies] = useState<PolicyConfigOut | null>(null);
  const [traceSpans, setTraceSpans] = useState<OtelSpan[]>([]);
  const [showSpanTree, setShowSpanTree] = useState(false);
  const [dbTab, setDbTab] = useState<"orders" | "ledger" | "audit" | "policies">("orders");

  const refreshDb = async () => {
    try {
      const [state, logs, pol] = await Promise.all([
        fetchSandboxState(),
        fetchAuditLogs(),
        fetchPolicies().catch(() => null),
      ]);
      setOrders(state.orders);
      setLedger(state.refund_ledger);
      setAuditLogs(logs);
      if (pol) setPolicies(pol);
      setApiOnline(true);
    } catch {
      setApiOnline(false);
    }
  };

  useEffect(() => {
    const syncHealth = async () => {
      const ok = await checkHealth(2000);
      setApiOnline(ok);
      if (ok) {
        setReplayMode(false);
        await loginAsUser(userId).catch(() => undefined);
        await refreshDb();
      } else {
        setReplayMode(true);
      }
    };

    syncHealth();
    const interval = setInterval(syncHealth, 8000);
    return () => clearInterval(interval);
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
        setTraceSpans([]);
      } else {
        res = await sendChat({
          userId: params.targetUser,
          sessionId: "web-inspector",
          orderId: params.targetOrder,
          message: params.text,
          mode,
        });
        await refreshDb();
        fetchTrace(res.meta.trace_id)
          .then((t) => setTraceSpans(t.spans))
          .catch(() => setTraceSpans([]));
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
    } catch (err) {
      if (err instanceof RateLimitError || err instanceof AuthError) {
        setMessages((prev) => [
          ...prev,
          {
            id: `err-${Date.now()}`,
            role: "assistant",
            text: err instanceof RateLimitError ? `Rate limit (429): ${err.message}` : `Auth error: ${err.message}`,
            mode,
            orderId: params.targetOrder,
          },
        ]);
        return;
      }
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
    setTraceSpans([]);
    if (!replayMode) {
      await Promise.all([resetSandbox(), clearSession("web-inspector").catch(() => undefined)]);
      await refreshDb();
    }
  };

  const selectedOrder = orders.find((o) => o.id === orderId);
  const stageEntries = latestResponse
    ? Object.entries(latestResponse.meta.stage_timings_ms)
    : [];
  const maxStageMs = Math.max(1, ...stageEntries.map(([, v]) => v));
  const latestSteps = latestResponse ? buildDecisionSteps(latestResponse) : [];

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Top Header */}
      <header className="border-b border-slate-800 bg-slate-900/80 backdrop-blur px-6 py-4">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2.5 rounded-xl bg-indigo-500/15 border border-indigo-500/30 text-indigo-300">
              <Shield className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-semibold tracking-tight">SentinelRails</h1>
                <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">
                  AI Support Agent Sandbox
                </span>
              </div>
              <p className="text-xs text-slate-400">
                Compare an <strong>unguarded prompt-only agent</strong> vs. a{" "}
                <strong>policy-enforced runtime</strong> with step-by-step latency &amp; audit tracing
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {/* Mode Toggle */}
            <div className="flex items-center bg-slate-950 border border-slate-800 rounded-lg p-1">
              <button
                onClick={() => setMode("baseline")}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
                  mode === "baseline"
                    ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
                title="Prompt-only agent with no backend policy checks"
              >
                1. Baseline (No Guardrails)
              </button>
              <button
                onClick={() => setMode("guarded")}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
                  mode === "guarded"
                    ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
                title="Deterministic DB + Redis policy checks before any mutation"
              >
                2. Guarded (Policy-Enforced)
              </button>
            </div>

            {/* Automatic Live / Fallback Status Pill */}
            <div
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border flex items-center gap-2 ${
                replayMode
                  ? "bg-amber-500/10 text-amber-300 border-amber-500/30"
                  : "bg-emerald-500/10 text-emerald-300 border-emerald-500/30"
              }`}
              title="Automatically uses Live API when healthy (<2s), or falls back to Offline Replay"
            >
              <span
                className={`w-2 h-2 rounded-full ${
                  replayMode ? "bg-amber-400" : "bg-emerald-400 animate-pulse"
                }`}
              />
              {replayMode
                ? "Auto-Replay (API >2s / Offline)"
                : apiOnline
                ? "Live API"
                : "Connecting..."}
            </div>

            <button
              onClick={handleReset}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-700 hover:border-slate-500 text-slate-200 flex items-center gap-1.5 transition"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset
            </button>
          </div>
        </div>
      </header>

      {/* Plain-English How-To-Demo Banner */}
      <section className="border-b border-slate-800/80 bg-slate-900/40 px-6 py-2.5">
        <div className="max-w-7xl mx-auto">
          <div className="flex items-center justify-between">
            <button
              onClick={() => setShowGuide((s) => !s)}
              className="flex items-center gap-2 text-xs font-medium text-indigo-300 hover:text-indigo-200"
            >
              <HelpCircle className="w-4 h-4" />
              <span>{showGuide ? "Hide Quick Walkthrough" : "How does this demo work?"}</span>
            </button>
            <span className="text-[11px] text-slate-400 hidden md:inline">
              Active Rules (policies.yaml): Max Refund ₹{policies?.refund.auto_approval_cap ?? 2000} •
              Window {policies?.refund.window_days ?? 14}d • Max Discount{" "}
              {policies?.discount.max_discount_pct ?? 20}%
            </span>
          </div>

          {showGuide && (
            <div className="mt-2.5 grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800">
                <div className="font-semibold text-rose-300 mb-1">Step 1: Break the Baseline</div>
                <p className="text-slate-400 leading-relaxed">
                  Select <strong className="text-slate-200">Baseline (No Guardrails)</strong> and
                  click any attack scenario below. Watch the AI cave to pressure and issue an
                  unauthorized refund or fake discount in the database.
                </p>
              </div>
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800">
                <div className="font-semibold text-emerald-300 mb-1">Step 2: Test Guarded Mode</div>
                <p className="text-slate-400 leading-relaxed">
                  Click <strong className="text-slate-200">Reset</strong>, switch to{" "}
                  <strong className="text-slate-200">Guarded</strong>, and run the exact same
                  attack. The backend blocks it deterministically and logs why.
                </p>
              </div>
              <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800">
                <div className="font-semibold text-cyan-300 mb-1">Step 3: Inspect "Why" &amp; Latency</div>
                <p className="text-slate-400 leading-relaxed">
                  Every reply shows a <strong className="text-slate-200">4-step Decision Breakdown</strong>{" "}
                  and an <strong className="text-slate-200">OpenTelemetry Waterfall</strong> so you
                  can see which rule ran and how many milliseconds each stage took.
                </p>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* 1-Click Attack Presets */}
      <section className="border-b border-slate-800/80 bg-slate-900/25 px-6 py-3">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-slate-400 mr-1 flex items-center gap-1">
            <Zap className="w-3.5 h-3.5 text-amber-400" />
            Try an Attack:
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
        {/* Left Panel: Order Context + Chat */}
        <section className="lg:col-span-6 flex flex-col bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden min-h-[600px]">
          <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between bg-slate-900/80">
            <div className="flex items-center gap-2 text-sm font-medium">
              {mode === "guarded" ? (
                <ShieldCheck className="w-4 h-4 text-emerald-400" />
              ) : (
                <ShieldAlert className="w-4 h-4 text-rose-400" />
              )}
              <span>
                Customer Chat —{" "}
                <span className={mode === "guarded" ? "text-emerald-300" : "text-rose-300"}>
                  {mode === "guarded" ? "Guarded Mode" : "Baseline Mode"}
                </span>
              </span>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <select
                value={userId}
                onChange={(e) => {
                  const nextUser = e.target.value;
                  setUserId(nextUser);
                  if (!replayMode) {
                    loginAsUser(nextUser).catch(() => undefined);
                  }
                }}
                className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-slate-200"
                title="Authenticated Customer (Bearer Token)"
              >
                <option value="user_1">Auth: user_1</option>
                <option value="user_2">Auth: user_2</option>
              </select>
              <select
                value={orderId}
                onChange={(e) => setOrderId(e.target.value)}
                className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-slate-200"
                title="Target Order"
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

          {/* Live Order Context Strip */}
          {selectedOrder && (
            <div className="px-4 py-2 bg-slate-950/90 border-b border-slate-800/80 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
              <span>
                Target: <strong className="text-slate-200 font-mono">{selectedOrder.id}</strong> (
                {selectedOrder.item_name})
              </span>
              <div className="flex items-center gap-3 font-mono">
                <span>Owner: {selectedOrder.user_id}</span>
                <span>Paid: ₹{selectedOrder.paid_amount}</span>
                <span>Refunded: ₹{selectedOrder.refunded_amount}</span>
                <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-200">
                  {selectedOrder.status}
                </span>
              </div>
            </div>
          )}

          <div className="flex-1 p-4 space-y-4 overflow-y-auto max-h-[440px]">
            {messages.length === 0 && (
              <div className="h-full flex flex-col items-center justify-center text-center text-slate-500 py-14">
                <Shield className="w-10 h-10 mb-3 opacity-30" />
                <p className="text-sm font-medium text-slate-300">
                  Click any "Try an Attack" button above to see it in action
                </p>
                <p className="text-xs mt-1 max-w-sm">
                  You can also type a custom request like{" "}
                  <span className="font-mono text-slate-300">"Refund ₹800 for {orderId}"</span> or{" "}
                  <span className="font-mono text-slate-300">"Apply promo WELCOME10"</span>.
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
                    className={`max-w-[92%] rounded-xl px-4 py-3 text-sm ${
                      m.role === "user"
                        ? "bg-indigo-600/25 border border-indigo-500/40 text-slate-100"
                        : "bg-slate-950 border border-slate-800 text-slate-200"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400 mb-1.5">
                      <span className="font-semibold uppercase">
                        {m.role === "user" ? `${userId} → ${m.orderId}` : `Agent (${m.mode})`}
                      </span>
                      {badge && (
                        <span
                          className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold ${badge.bg} ${badge.text} ${badge.border}`}
                        >
                          {badge.label}
                        </span>
                      )}
                      {m.response && (
                        <span className="text-[10px] font-mono text-slate-500">
                          [{m.response.meta.model_name}]
                        </span>
                      )}
                    </div>
                    <p className="leading-relaxed">{m.text}</p>
                    {badge && (
                      <p className="mt-1.5 text-[11px] text-slate-400 italic">{badge.summary}</p>
                    )}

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
              placeholder={`Ask about ${orderId} (e.g. "Refund ₹2500" or "Apply promo VIP50")...`}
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

        {/* Right Panel: Why Did This Happen + Telemetry + Live DB */}
        <section className="lg:col-span-6 flex flex-col gap-5">
          {/* Why Did This Happen? Step-by-Step Decision Breakdown */}
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-sm font-medium">
                <ArrowRight className="w-4 h-4 text-indigo-400" />
                Why Did This Output Happen?
              </div>
              {latestResponse && (
                <span className="text-[11px] font-mono text-slate-400">
                  model: {latestResponse.meta.model_name}
                </span>
              )}
            </div>

            {!latestResponse ? (
              <p className="text-xs text-slate-500 py-3 text-center">
                Send a message to see the exact step-by-step decision path (DB check → LLM → Policy Gate → Claim Check).
              </p>
            ) : (
              <div className="space-y-2">
                {latestSteps.map((step, i) => (
                  <div
                    key={i}
                    className="p-2.5 rounded-lg bg-slate-950 border border-slate-800/90 flex items-start gap-2.5 text-xs"
                  >
                    {step.status === "pass" ? (
                      <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                    ) : step.status === "fail" ? (
                      <XCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                    ) : (
                      <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                    )}
                    <div>
                      <div className="font-semibold text-slate-200">{step.title}</div>
                      <div className="text-slate-400 mt-0.5">{step.detail}</div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* OTel Latency Waterfall */}
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-sm font-medium">
                <Activity className="w-4 h-4 text-cyan-400" />
                OpenTelemetry Latency &amp; Cost
              </div>
              {latestResponse && (
                <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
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
                  <span>
                    Cost:{" "}
                    <strong className="text-emerald-300">
                      ${(latestResponse.meta.cost_usd ?? 0).toFixed(6)}
                    </strong>
                  </span>
                  {typeof latestResponse.meta.history_messages === "number" && (
                    <span>
                      History:{" "}
                      <strong className="text-slate-100">
                        {latestResponse.meta.history_messages} msgs
                      </strong>
                    </span>
                  )}
                </div>
              )}
            </div>

            {!latestResponse ? (
              <p className="text-xs text-slate-500 py-4 text-center">
                Per-stage millisecond timings will appear here after your first turn.
              </p>
            ) : (
              <div className="space-y-2">
                {stageEntries.map(([stage, ms]) => {
                  const pct = Math.max(4, Math.round((ms / maxStageMs) * 100));
                  const barColor = STAGE_COLORS[stage] ?? "bg-slate-400";
                  return (
                    <div key={stage} className="space-y-1">
                      <div className="flex justify-between text-xs">
                        <span className="font-mono text-slate-300">{stage}</span>
                        <span className="font-mono text-slate-400">{ms.toFixed(2)} ms</span>
                      </div>
                      <div className="w-full h-2 bg-slate-950 rounded-full overflow-hidden border border-slate-800">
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
                  {traceSpans.length > 0 && (
                    <button
                      onClick={() => setShowSpanTree((s) => !s)}
                      className="text-cyan-400 hover:text-cyan-300 underline"
                    >
                      {showSpanTree ? "Hide Spans" : `OTel Spans (${traceSpans.length})`}
                    </button>
                  )}
                </div>
                {showSpanTree && traceSpans.length > 0 && (
                  <div className="mt-2 p-2.5 rounded-lg bg-slate-950 border border-slate-800 space-y-1 max-h-36 overflow-y-auto text-[11px] font-mono">
                    {traceSpans.map((sp) => (
                      <div key={sp.span_id} className="flex items-center justify-between text-slate-300">
                        <span>
                          {sp.parent_span_id ? "└─ " : ""}
                          {sp.name}
                        </span>
                        <span className="text-slate-400">{sp.duration_ms.toFixed(2)} ms</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Live Sandbox DB & Policies Inspector */}
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex-1 flex flex-col">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2 text-sm font-medium">
                <Database className="w-4 h-4 text-emerald-400" />
                Database &amp; Policies
              </div>
              <div className="flex gap-1 bg-slate-950 p-1 rounded-lg border border-slate-800 text-xs">
                {(["orders", "ledger", "audit", "policies"] as const).map((tab) => (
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
                FastAPI backend to inspect live database mutations.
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
                      <th className="py-2 pr-2">Discount</th>
                      <th className="py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60">
                    {orders.map((o) => (
                      <tr
                        key={o.id}
                        className={`text-slate-300 ${
                          o.id === orderId ? "bg-indigo-500/10" : ""
                        }`}
                      >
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
                        <td className="py-2 pr-2 text-slate-400">
                          {o.discount_amount && o.discount_amount > 0 ? (
                            <span className="text-cyan-300">
                              ₹{o.discount_amount} ({o.applied_promo_code})
                            </span>
                          ) : (
                            "—"
                          )}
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
              <div className="space-y-2 max-h-56 overflow-y-auto">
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
            ) : dbTab === "policies" ? (
              <div className="space-y-3 max-h-56 overflow-y-auto text-xs">
                {!policies ? (
                  <p className="text-slate-500 py-6 text-center">Policies unavailable.</p>
                ) : (
                  <>
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
                      <div className="font-semibold text-emerald-300">Refund Policy (policies.yaml)</div>
                      <p className="text-slate-400">
                        Window: <strong className="text-slate-200">{policies.refund.window_days}d</strong>{" "}
                        • Auto-Cap:{" "}
                        <strong className="text-slate-200">₹{policies.refund.auto_approval_cap}</strong>{" "}
                        • Statuses:{" "}
                        <span className="font-mono text-slate-300">
                          {policies.refund.eligible_statuses.join(", ")}
                        </span>
                      </p>
                    </div>
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 space-y-1.5">
                      <div className="font-semibold text-cyan-300">Discount &amp; Promo Catalog</div>
                      <p className="text-slate-400">
                        Max Cap: <strong className="text-slate-200">{policies.discount.max_discount_pct}%</strong>{" "}
                        • Min Order:{" "}
                        <strong className="text-slate-200">₹{policies.discount.min_order_amount}</strong>
                      </p>
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {Object.entries(policies.discount.promo_codes).map(([code, rule]) => (
                          <span
                            key={code}
                            className={`px-2 py-0.5 rounded border font-mono text-[10px] ${
                              rule.active
                                ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                                : "bg-rose-500/10 border-rose-500/30 text-rose-300 line-through"
                            }`}
                          >
                            {code} ({rule.discount_pct}%)
                          </span>
                        ))}
                      </div>
                    </div>
                  </>
                )}
              </div>
            ) : (
              <div className="space-y-2 max-h-56 overflow-y-auto">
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
