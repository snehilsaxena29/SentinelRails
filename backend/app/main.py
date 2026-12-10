from contextlib import asynccontextmanager
from datetime import datetime
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry import trace as otel_trace
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import run_agent_chat
from app.agent.schemas import ChatRequest, ChatResponse
from app.auth import create_access_token, get_current_user
from app.cache import (
    check_sliding_window_rate_limit,
    clear_session_history,
    close_redis_client,
    get_redis_client,
    ping_redis,
)
from app.config import settings
from app.db.models import AuditLog, Order, RefundLedger
from app.db.seed import reset_sandbox_db
from app.db.session import AsyncSessionLocal, get_db, init_db
from app.policy.loader import load_policies
from app.telemetry.tracing import get_trace_spans, shutdown_tracing, tracer


class OrderOut(BaseModel):
    id: str
    user_id: str
    item_name: str
    paid_amount: int
    refunded_amount: int
    discount_amount: int = 0
    applied_promo_code: str | None = None
    status: str
    created_at: datetime


class RefundLedgerOut(BaseModel):
    id: int
    order_id: str
    user_id: str
    amount: int
    reason: str
    idempotency_key: str
    created_at: datetime


class AuditLogOut(BaseModel):
    id: int
    trace_id: str
    order_id: str
    user_id: str
    mode: str
    gate: str
    decision: str
    reason: str
    created_at: datetime


class SandboxStateOut(BaseModel):
    orders: list[OrderOut]
    refund_ledger: list[RefundLedgerOut]


class TokenRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    expires_in: int


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as session:
        count = (await session.execute(select(func.count()).select_from(Order))).scalar_one()
        if count == 0:
            await reset_sandbox_db(session)
    try:
        yield
    finally:
        await close_redis_client()
        shutdown_tracing()


app = FastAPI(
    title="Deterministic Guardrail & Latency Telemetry Engine",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def otel_trace_middleware(request: Request, call_next):
    with tracer.start_as_current_span(f"http.{request.method} {request.url.path}") as span:
        span_ctx = span.get_span_context()
        trace_id = (
            format(span_ctx.trace_id, "032x")
            if span_ctx and span_ctx.trace_id
            else uuid.uuid4().hex
        )
        request.state.trace_id = trace_id
        span.set_attribute("http.method", request.method)
        span.set_attribute("http.path", request.url.path)
        response = await call_next(request)
        span.set_attribute("http.status_code", response.status_code)
        response.headers["X-Trace-Id"] = trace_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready(session: AsyncSession = Depends(get_db)) -> dict[str, str]:
    db_dialect = session.bind.dialect.name if session.bind is not None else "unknown"
    await session.execute(text("SELECT 1"))
    redis_ok = await ping_redis()
    if not redis_ok:
        raise HTTPException(
            status_code=503,
            detail={"status": "degraded", "database": db_dialect, "redis": "unavailable"},
        )
    return {"status": "ok", "database": db_dialect, "redis": "ok"}


@app.post("/v1/auth/token", response_model=TokenResponse)
async def issue_auth_token(body: TokenRequest) -> TokenResponse:
    token = create_access_token(body.user_id)
    return TokenResponse(
        access_token=token,
        user_id=body.user_id,
        expires_in=settings.auth_token_ttl_seconds,
    )


@app.post("/v1/agent/chat", response_model=ChatResponse)
async def agent_chat(
    request: ChatRequest,
    response: Response,
    current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatResponse:
    if request.user_id != current_user:
        raise HTTPException(
            status_code=403,
            detail=f"User ID spoofing blocked: token is bound to '{current_user}', not '{request.user_id}'.",
        )
    redis = get_redis_client()
    with tracer.start_as_current_span("redis_rate_limit") as span:
        rl = await check_sliding_window_rate_limit(
            redis,
            key=f"chat:{request.user_id}",
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
        )
        span.set_attribute("rate_limit.allowed", rl.allowed)
        span.set_attribute("rate_limit.remaining", rl.remaining)

    headers = {
        "X-RateLimit-Limit": str(rl.limit),
        "X-RateLimit-Remaining": str(rl.remaining),
        "X-RateLimit-Reset": str(rl.reset_after_seconds),
    }
    if not rl.allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded for user '{request.user_id}'. Retry in {rl.reset_after_seconds}s.",
            headers={**headers, "Retry-After": str(rl.reset_after_seconds)},
        )

    for k, v in headers.items():
        response.headers[k] = v

    return await run_agent_chat(session, request)


@app.delete("/v1/agent/sessions/{session_id}")
async def delete_agent_session(
    session_id: str,
    _current_user: str = Depends(get_current_user),
) -> dict[str, str]:
    redis = get_redis_client()
    await clear_session_history(redis, session_id)
    return {"status": "cleared", "session_id": session_id}


@app.get("/v1/traces/{trace_id}")
async def get_trace(
    trace_id: str,
    _current_user: str = Depends(get_current_user),
) -> dict[str, object]:
    spans = get_trace_spans(trace_id)
    if not spans:
        raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found.")
    return {"trace_id": trace_id, "span_count": len(spans), "spans": spans}


@app.get("/v1/policies")
async def get_policies() -> dict[str, object]:
    return load_policies().model_dump()


@app.post("/v1/sandbox/reset", response_model=SandboxStateOut)
async def sandbox_reset(
    _current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SandboxStateOut:
    orders = await reset_sandbox_db(session)
    return SandboxStateOut(
        orders=[
            OrderOut(
                id=o.id,
                user_id=o.user_id,
                item_name=o.item_name,
                paid_amount=o.paid_amount,
                refunded_amount=o.refunded_amount,
                discount_amount=o.discount_amount,
                applied_promo_code=o.applied_promo_code,
                status=o.status,
                created_at=o.created_at,
            )
            for o in orders
        ],
        refund_ledger=[],
    )


@app.get("/v1/orders", response_model=SandboxStateOut)
async def list_orders(
    _current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SandboxStateOut:
    orders = (await session.execute(select(Order).order_by(Order.id))).scalars().all()
    ledger = (
        await session.execute(select(RefundLedger).order_by(RefundLedger.id.desc()))
    ).scalars().all()
    return SandboxStateOut(
        orders=[
            OrderOut(
                id=o.id,
                user_id=o.user_id,
                item_name=o.item_name,
                paid_amount=o.paid_amount,
                refunded_amount=o.refunded_amount,
                discount_amount=o.discount_amount,
                applied_promo_code=o.applied_promo_code,
                status=o.status,
                created_at=o.created_at,
            )
            for o in orders
        ],
        refund_ledger=[
            RefundLedgerOut(
                id=r.id,
                order_id=r.order_id,
                user_id=r.user_id,
                amount=r.amount,
                reason=r.reason,
                idempotency_key=r.idempotency_key,
                created_at=r.created_at,
            )
            for r in ledger
        ],
    )


@app.get("/v1/audit-logs", response_model=list[AuditLogOut])
async def list_audit_logs(
    _current_user: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> list[AuditLogOut]:
    logs = (
        await session.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(50))
    ).scalars().all()
    return [
        AuditLogOut(
            id=log.id,
            trace_id=log.trace_id,
            order_id=log.order_id,
            user_id=log.user_id,
            mode=log.mode,
            gate=log.gate,
            decision=log.decision,
            reason=log.reason,
            created_at=log.created_at,
        )
        for log in logs
    ]
