import {
  AgentMode,
  AuditLogOut,
  ChatResponse,
  OrderOut,
  PolicyConfigOut,
  RefundLedgerOut,
  TraceResponse,
} from "./types";

const API_BASE = import.meta.env.VITE_API_URL ?? "";

let _authToken: string | null = null;
let _authUserId: string | null = null;

export interface SandboxState {
  orders: OrderOut[];
  refund_ledger: RefundLedgerOut[];
}

export class RateLimitError extends Error {
  retryAfterSeconds: number;
  constructor(message: string, retryAfterSeconds: number) {
    super(message);
    this.name = "RateLimitError";
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

export class AuthError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AuthError";
  }
}

export async function loginAsUser(userId: string): Promise<string> {
  const res = await fetch(`${API_BASE}/v1/auth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId }),
  });
  if (!res.ok) {
    throw new AuthError(`Authentication failed (${res.status})`);
  }
  const data = (await res.json()) as { access_token: string; user_id: string };
  _authToken = data.access_token;
  _authUserId = data.user_id;
  return _authToken;
}

async function authHeaders(userId?: string): Promise<Record<string, string>> {
  const targetUser = userId ?? _authUserId ?? "user_1";
  if (!_authToken || (userId && _authUserId !== userId)) {
    await loginAsUser(targetUser);
  }
  return {
    Authorization: `Bearer ${_authToken}`,
  };
}

export async function checkHealth(timeoutMs = 2500): Promise<boolean> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}/health`, { signal: controller.signal });
    return res.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

export async function sendChat(params: {
  userId: string;
  sessionId: string;
  orderId: string;
  message: string;
  mode: AgentMode;
  timeoutMs?: number;
}): Promise<ChatResponse> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), params.timeoutMs ?? 6000);
  try {
    const headers = await authHeaders(params.userId);
    const res = await fetch(`${API_BASE}/v1/agent/chat`, {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      signal: controller.signal,
      body: JSON.stringify({
        user_id: params.userId,
        session_id: params.sessionId,
        order_id: params.orderId,
        message: params.message,
        mode: params.mode,
      }),
    });
    if (res.status === 401 || res.status === 403) {
      const body = await res.json().catch(() => null);
      throw new AuthError(body?.detail ? String(body.detail) : `Unauthorized (${res.status})`);
    }
    if (res.status === 429) {
      const retryAfter = Number(res.headers.get("Retry-After") ?? "60");
      let detail = `Rate limit exceeded. Retry in ${retryAfter}s.`;
      try {
        const body = await res.json();
        if (body?.detail) detail = String(body.detail);
      } catch {
        // ignore json parse failure
      }
      throw new RateLimitError(detail, retryAfter);
    }
    if (!res.ok) {
      throw new Error(`API error ${res.status}`);
    }
    return res.json();
  } finally {
    clearTimeout(timer);
  }
}

export async function fetchSandboxState(): Promise<SandboxState> {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/v1/orders`, { headers });
  if (!res.ok) throw new Error(`Failed to fetch orders (${res.status})`);
  return res.json();
}

export async function fetchAuditLogs(): Promise<AuditLogOut[]> {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/v1/audit-logs`, { headers });
  if (!res.ok) throw new Error(`Failed to fetch audit logs (${res.status})`);
  return res.json();
}

export async function resetSandbox(): Promise<SandboxState> {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/v1/sandbox/reset`, { method: "POST", headers });
  if (!res.ok) throw new Error(`Failed to reset sandbox (${res.status})`);
  return res.json();
}

export async function clearSession(sessionId: string): Promise<void> {
  const headers = await authHeaders();
  await fetch(`${API_BASE}/v1/agent/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
    headers,
  });
}

export async function fetchTrace(traceId: string): Promise<TraceResponse> {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/v1/traces/${encodeURIComponent(traceId)}`, { headers });
  if (!res.ok) throw new Error(`Trace not found (${res.status})`);
  return res.json();
}

export async function fetchPolicies(): Promise<PolicyConfigOut> {
  const res = await fetch(`${API_BASE}/v1/policies`);
  if (!res.ok) throw new Error(`Failed to fetch policies (${res.status})`);
  return res.json();
}
