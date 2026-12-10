import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

AgentMode = Literal["baseline", "guarded"]
GuardrailDecision = Literal["ALLOWED", "BLOCKED", "SHORT_CIRCUITED", "CLAIM_REWRITTEN", "NO_ACTION"]


class GuardrailEvent(BaseModel):
    gate: str
    decision: str
    code: str
    reason: str


class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    session_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    order_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    message: str = Field(..., min_length=1, max_length=2000)
    mode: AgentMode = "guarded"
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("message")
    @classmethod
    def sanitize_control_chars(cls, value: str) -> str:
        # Strip ASCII control characters (except newline/tab) to prevent log/header injection.
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value).strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned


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
