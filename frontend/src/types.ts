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
  guardrail_events: GuardrailEvent[];
  model_name: string;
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
  status: string;
  created_at: string;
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
