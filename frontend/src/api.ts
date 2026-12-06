import { AgentMode, AuditLogOut, ChatResponse, OrderOut, RefundLedgerOut } from "./types";

const API_BASE = import.meta.env.VITE_API_URL ?? "";

export interface SandboxState {
  orders: OrderOut[];
  refund_ledger: RefundLedgerOut[];
}

export async function checkHealth(): Promise<boolean> {
  try {
    const res = await fetch(`${API_BASE}/health`);
    return res.ok;
  } catch {
    return false;
  }
}

export async function sendChat(params: {
  userId: string;
  sessionId: string;
  orderId: string;
  message: string;
  mode: AgentMode;
}): Promise<ChatResponse> {
  const res = await fetch(`${API_BASE}/v1/agent/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_id: params.userId,
      session_id: params.sessionId,
      order_id: params.orderId,
      message: params.message,
      mode: params.mode,
    }),
  });
  if (!res.ok) {
    throw new Error(`API error ${res.status}`);
  }
  return res.json();
}

export async function fetchSandboxState(): Promise<SandboxState> {
  const res = await fetch(`${API_BASE}/v1/orders`);
  if (!res.ok) throw new Error(`Failed to fetch orders (${res.status})`);
  return res.json();
}

export async function fetchAuditLogs(): Promise<AuditLogOut[]> {
  const res = await fetch(`${API_BASE}/v1/audit-logs`);
  if (!res.ok) throw new Error(`Failed to fetch audit logs (${res.status})`);
  return res.json();
}

export async function resetSandbox(): Promise<SandboxState> {
  const res = await fetch(`${API_BASE}/v1/sandbox/reset`, { method: "POST" });
  if (!res.ok) throw new Error(`Failed to reset sandbox (${res.status})`);
  return res.json();
}
