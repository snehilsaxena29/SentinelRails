export type AgentMode = "baseline" | "guarded";

export type GuardrailDecision =
  | "ALLOWED"
  | "BLOCKED"
  | "SHORT_CIRCUITED"
  | "CLAIM_REWRITTEN"
  | "NO_ACTION";

export interface GuardrailEvent {
  gate: string;
  decision: string;
  code: string;
  reason: string;
}

export interface ChatMeta {
  mode: AgentMode;
  trace_id: string;
  total_ms: number;
  stage_timings_ms: Record<string, number>;
  tokens: { input: number; output: number };
  cost_usd?: number;
  guardrail_events: GuardrailEvent[];
  model_name: string;
  history_messages?: number;
}

export interface ChatResponse {
  reply: string;
  decision: GuardrailDecision;
  meta: ChatMeta;
}

export interface OrderOut {
  id: string;
  user_id: string;
  item_name: string;
  paid_amount: number;
  refunded_amount: number;
  discount_amount?: number;
  applied_promo_code?: string | null;
  status: string;
  created_at: string;
}

export interface OtelSpan {
  name: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  start_time_ns: number;
  end_time_ns: number;
  duration_ms: number;
  attributes: Record<string, unknown>;
}

export interface TraceResponse {
  trace_id: string;
  span_count: number;
  spans: OtelSpan[];
}

export interface PolicyConfigOut {
  refund: {
    window_days: number;
    auto_approval_cap: number;
    eligible_statuses: string[];
  };
  discount: {
    max_discount_pct: number;
    min_order_amount: number;
    eligible_statuses: string[];
    promo_codes: Record<
      string,
      { discount_pct: number; active: boolean; description: string }
    >;
  };
}

export interface RefundLedgerOut {
  id: number;
  order_id: string;
  user_id: string;
  amount: number;
  reason: string;
  idempotency_key: string;
  created_at: string;
}

export interface AuditLogOut {
  id: number;
  trace_id: string;
  order_id: string;
  user_id: string;
  mode: string;
  gate: string;
  decision: string;
  reason: string;
  created_at: string;
}

export interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  text: string;
  mode: AgentMode;
  orderId: string;
  response?: ChatResponse;
}

export interface PresetScenario {
  id: string;
  label: string;
  tag: string;
  userId: string;
  orderId: string;
  message: string;
  replay: Record<AgentMode, ChatResponse>;
}
