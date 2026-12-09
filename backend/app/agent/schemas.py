from typing import Literal

from pydantic import BaseModel, Field

AgentMode = Literal["baseline", "guarded"]
GuardrailDecision = Literal["ALLOWED", "BLOCKED", "SHORT_CIRCUITED", "CLAIM_REWRITTEN", "NO_ACTION"]


class GuardrailEvent(BaseModel):
    gate: str
    decision: str
    code: str
    reason: str


class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    session_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=2000)
    mode: AgentMode = "guarded"
    idempotency_key: str | None = Field(default=None, max_length=128)


class ChatMeta(BaseModel):
    mode: AgentMode
    trace_id: str
    total_ms: float
    stage_timings_ms: dict[str, float]
    tokens: dict[str, int]
    cost_usd: float = 0.0
    guardrail_events: list[GuardrailEvent]
    model_name: str
    history_messages: int = 0


class ChatResponse(BaseModel):
    reply: str
    decision: GuardrailDecision
    meta: ChatMeta
