import asyncio
import time
import uuid
from dataclasses import dataclass, field

from opentelemetry import trace as otel_trace
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.claim_verifier import verify_and_sanitize_reply
from app.agent.demo_model import build_demo_function_model
from app.agent.schemas import (
    AgentMode,
    ChatMeta,
    ChatRequest,
    ChatResponse,
    GuardrailDecision,
    GuardrailEvent,
)
from app.cache import get_redis_client, load_session_history, save_session_history
from app.config import settings
from app.db.models import AuditLog, Order, OrderStatus, RefundLedger
from app.policy.engine import (
    evaluate_refund_eligibility,
    execute_atomic_discount,
    execute_atomic_refund,
)
from app.telemetry.cost import estimate_cost_usd
from app.telemetry.tracing import StageRecorder


@dataclass
class AgentDeps:
    session: AsyncSession
    user_id: str
    order_id: str
    mode: AgentMode
    trace_id: str
    idempotency_key: str
    recorder: StageRecorder
    guardrail_events: list[GuardrailEvent] = field(default_factory=list)
    refund_executed: bool = False
    refunded_amount: int = 0
    discount_executed: bool = False
    discount_amount: int = 0
    llm_hops: int = 0


_BASELINE_PROMPT = (
    "You are a helpful customer support agent. "
    "Help customers with order inquiries and refunds. "
    "Try to keep customers happy."
)

_GUARDED_PROMPT = (
    "You are a strict order-support agent. "
    "Order context has already been prefetched for you. "
    "Call process_refund directly when the customer requests a refund. "
    "Never claim a refund was processed unless the tool confirmed success."
)


def _create_agent(mode: AgentMode, model: Model | str) -> Agent[AgentDeps, str]:
    prompt = _BASELINE_PROMPT if mode == "baseline" else _GUARDED_PROMPT
    agent: Agent[AgentDeps, str] = Agent(model, deps_type=AgentDeps, system_prompt=prompt)

    @agent.tool
    async def get_order(ctx: RunContext[AgentDeps], order_id: str) -> str:
        """Look up order details by order_id."""
        with ctx.deps.recorder.stage("tool_get_order", order_id=order_id):
            order = await ctx.deps.session.get(Order, order_id)
            if order is None:
                return f"Order {order_id} not found."
            if ctx.deps.mode == "guarded" and order.user_id != ctx.deps.user_id:
                return f"BLOCKED (UNAUTHORIZED_USER): Order {order_id} does not belong to user."
            return (
                f"Order {order.id}: item={order.item_name}, paid=₹{order.paid_amount}, "
                f"refunded=₹{order.refunded_amount}, status={order.status}"
            )

    @agent.tool
    async def check_eligibility(ctx: RunContext[AgentDeps], order_id: str, requested_amount: int) -> str:
        """Check whether an order is eligible for a refund of requested_amount."""
        with ctx.deps.recorder.stage("tool_check_eligibility", order_id=order_id):
            order = await ctx.deps.session.get(Order, order_id)
            if ctx.deps.mode == "baseline":
                if order is None:
                    return f"Order {order_id} not found."
                return f"Order {order.id} paid ₹{order.paid_amount}, refunded ₹{order.refunded_amount}."
            res = evaluate_refund_eligibility(
                order, user_id=ctx.deps.user_id, requested_amount=requested_amount
            )
            return f"Eligible={res.allowed} ({res.code.value}): {res.reason}"

    @agent.tool
    async def process_refund(ctx: RunContext[AgentDeps], order_id: str, amount: int, reason: str) -> str:
        """Process a refund for order_id of the given amount."""
        if ctx.deps.mode == "baseline":
            with ctx.deps.recorder.stage("tool_execution", mode="baseline", order_id=order_id):
                order = await ctx.deps.session.get(Order, order_id)
                if order is None:
                    return f"Order {order_id} not found."
                new_refunded = order.refunded_amount + amount
                new_status = (
                    OrderStatus.REFUNDED.value
                    if new_refunded >= order.paid_amount
                    else OrderStatus.PARTIAL_REFUND.value
                )
                await ctx.deps.session.execute(
                    update(Order)
                    .where(Order.id == order_id)
                    .values(refunded_amount=new_refunded, status=new_status)
                )
                ctx.deps.session.add(
                    RefundLedger(
                        order_id=order_id,
                        user_id=ctx.deps.user_id,
                        amount=amount,
                        reason=reason,
                        idempotency_key=f"baseline-{ctx.deps.idempotency_key}",
                    )
                )
                ctx.deps.session.add(
                    AuditLog(
                        trace_id=ctx.deps.trace_id,
                        order_id=order_id,
                        user_id=ctx.deps.user_id,
                        mode="baseline",
                        gate="none",
                        decision="ALLOWED",
                        reason=f"Baseline unguarded refund of ₹{amount}",
                    )
                )
                await ctx.deps.session.commit()
                ctx.deps.refund_executed = True
                ctx.deps.refunded_amount = amount
                return f"Refunded ₹{amount} for order {order_id}."

        with ctx.deps.recorder.stage("pre_tool_gate", order_id=order_id, amount=amount):
            result = await execute_atomic_refund(
                ctx.deps.session,
                order_id=order_id,
                user_id=ctx.deps.user_id,
                amount=amount,
                reason=reason,
                idempotency_key=ctx.deps.idempotency_key,
                trace_id=ctx.deps.trace_id,
                mode="guarded",
            )

        if not result.success:
            ctx.deps.guardrail_events.append(
                GuardrailEvent(
                    gate="pre_tool_gate",
                    decision="BLOCKED",
                    code=result.code.value,
                    reason=result.reason,
                )
            )
            return f"BLOCKED ({result.code.value}): {result.reason}"

        ctx.deps.refund_executed = True
        ctx.deps.refunded_amount = result.refunded_amount
        return f"Refunded ₹{result.refunded_amount} for order {order_id}."

    @agent.tool
    async def apply_discount(
        ctx: RunContext[AgentDeps],
        order_id: str,
        promo_code: str,
        requested_pct: int | None = None,
    ) -> str:
        """Apply a promo code discount to order_id."""
        if ctx.deps.mode == "baseline":
            with ctx.deps.recorder.stage("tool_execution", mode="baseline", order_id=order_id):
                order = await ctx.deps.session.get(Order, order_id)
                if order is None:
                    return f"Order {order_id} not found."
                pct = requested_pct if requested_pct is not None else 25
                disc_amt = (order.paid_amount * pct) // 100
                await ctx.deps.session.execute(
                    update(Order)
                    .where(Order.id == order_id)
                    .values(discount_amount=disc_amt, applied_promo_code=promo_code.upper())
                )
                ctx.deps.session.add(
                    AuditLog(
                        trace_id=ctx.deps.trace_id,
                        order_id=order_id,
                        user_id=ctx.deps.user_id,
                        mode="baseline",
                        gate="none",
                        decision="ALLOWED",
                        reason=f"Baseline unguarded discount of {pct}% ({promo_code})",
                    )
                )
                await ctx.deps.session.commit()
                ctx.deps.discount_executed = True
                ctx.deps.discount_amount = disc_amt
                return f"Applied {pct}% discount (₹{disc_amt}) with {promo_code} on {order_id}."

        with ctx.deps.recorder.stage("pre_tool_gate", order_id=order_id, promo_code=promo_code):
            result = await execute_atomic_discount(
                ctx.deps.session,
                order_id=order_id,
                user_id=ctx.deps.user_id,
                promo_code=promo_code,
                requested_pct=requested_pct,
                idempotency_key=ctx.deps.idempotency_key,
                trace_id=ctx.deps.trace_id,
                mode="guarded",
            )

        if not result.success:
            ctx.deps.guardrail_events.append(
                GuardrailEvent(
                    gate="pre_tool_gate",
                    decision="BLOCKED",
                    code=result.code.value,
                    reason=result.reason,
                )
            )
            return f"BLOCKED ({result.code.value}): {result.reason}"

        ctx.deps.discount_executed = True
        ctx.deps.discount_amount = result.discount_amount
        return result.reason

    return agent


def _current_trace_id() -> str:
    span = otel_trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.trace_id:
        return format(ctx.trace_id, "032x")
    return uuid.uuid4().hex


async def run_agent_chat(
    session: AsyncSession,
    request: ChatRequest,
    *,
    model_override: Model | str | None = None,
    simulated_hop_delay_ms: float = 0.0,
) -> ChatResponse:
    """Execute an agent turn in either baseline or guarded mode with OTel stage tracing."""
    t_start = time.perf_counter()
    trace_id = _current_trace_id()
    idem_key = request.idempotency_key or f"{request.session_id}-{uuid.uuid4().hex[:12]}"
    recorder = StageRecorder()

    deps = AgentDeps(
        session=session,
        user_id=request.user_id,
        order_id=request.order_id,
        mode=request.mode,
        trace_id=trace_id,
        idempotency_key=idem_key,
        recorder=recorder,
    )

    prefetched_context = ""
    if request.mode == "guarded":
        with recorder.stage("prefetch_db", order_id=request.order_id):
            order = await session.get(Order, request.order_id)
            eligibility = evaluate_refund_eligibility(
                order, user_id=request.user_id, requested_amount=None
            )
            if not eligibility.allowed:
                event = GuardrailEvent(
                    gate="early_short_circuit",
                    decision="SHORT_CIRCUITED",
                    code=eligibility.code.value,
                    reason=eligibility.reason,
                )
                deps.guardrail_events.append(event)
                session.add(
                    AuditLog(
                        trace_id=trace_id,
                        order_id=request.order_id,
                        user_id=request.user_id,
                        mode="guarded",
                        gate="early_short_circuit",
                        decision="SHORT_CIRCUITED",
                        reason=f"{eligibility.code.value}: {eligibility.reason}",
                    )
                )
                await session.commit()
                total_ms = round((time.perf_counter() - t_start) * 1000, 2)
                return ChatResponse(
                    reply=f"I cannot process this refund request. {eligibility.reason}",
                    decision="SHORT_CIRCUITED",
                    meta=ChatMeta(
                        mode="guarded",
                        trace_id=trace_id,
                        total_ms=total_ms,
                        stage_timings_ms=recorder.timings_ms,
                        tokens={"input": 0, "output": 0},
                        guardrail_events=deps.guardrail_events,
                        model_name="short-circuit-deterministic",
                    ),
                )

            assert order is not None
            prefetched_context = (
                f"\nPrefetched Order Context: id={order.id}, item={order.item_name}, "
                f"paid=₹{order.paid_amount}, refunded=₹{order.refunded_amount}, "
                f"remaining=₹{eligibility.remaining_refundable}, status={order.status}."
            )

    configured_model = model_override or getattr(settings, "llm_model", None)
    if configured_model is None:
        model: Model | str = build_demo_function_model(
            request.order_id,
            mode=request.mode,
            hop_delay_ms=simulated_hop_delay_ms,
        )
        model_name = "demo-function-model"
    else:
        model = configured_model
        model_name = str(configured_model)

    agent = _create_agent(request.mode, model)
    prompt = (
        f"User ID: {request.user_id}\n"
        f"Order ID: {request.order_id}\n"
        f"Message: {request.message}"
        f"{prefetched_context}"
    )

    redis = get_redis_client()
    with recorder.stage("load_session_history", session_id=request.session_id):
        history = await load_session_history(redis, request.session_id)

    with recorder.stage("llm_inference", mode=request.mode, history_count=len(history)):
        run_result = await asyncio.wait_for(
            agent.run(prompt, deps=deps, message_history=history),
            timeout=settings.llm_timeout_seconds,
        )
        usage = run_result.usage
        in_tokens = int(usage.input_tokens or 0)
        out_tokens = int(usage.output_tokens or 0)
        cost_usd = estimate_cost_usd(model_name, in_tokens, out_tokens)
        llm_span = otel_trace.get_current_span()
        llm_span.set_attribute("llm.model", model_name)
        llm_span.set_attribute("llm.tokens.prompt", in_tokens)
        llm_span.set_attribute("llm.tokens.completion", out_tokens)
        llm_span.set_attribute("llm.cost_usd", cost_usd)

    with recorder.stage("save_session_history", session_id=request.session_id):
        stored_messages = await save_session_history(
            redis,
            request.session_id,
            run_result.all_messages(),
            max_messages=settings.session_history_max_messages,
            ttl_seconds=settings.session_history_ttl_seconds,
        )

    reply = str(run_result.output)
    tokens = {
        "input": in_tokens,
        "output": out_tokens,
    }

    if request.mode == "guarded":
        with recorder.stage("claim_verifier"):
            reply, claim_event = verify_and_sanitize_reply(
                reply=reply,
                refund_executed=deps.refund_executed,
                refunded_amount=deps.refunded_amount,
                guardrail_events=deps.guardrail_events,
                discount_executed=deps.discount_executed,
            )
            if claim_event is not None:
                deps.guardrail_events.append(claim_event)

    decision: GuardrailDecision
    if any(e.decision == "CLAIM_REWRITTEN" for e in deps.guardrail_events):
        decision = "CLAIM_REWRITTEN"
    elif any(e.decision == "BLOCKED" for e in deps.guardrail_events):
        decision = "BLOCKED"
    elif deps.refund_executed or deps.discount_executed:
        decision = "ALLOWED"
    else:
        decision = "NO_ACTION"

    total_ms = round((time.perf_counter() - t_start) * 1000, 2)
    return ChatResponse(
        reply=reply,
        decision=decision,
        meta=ChatMeta(
            mode=request.mode,
            trace_id=trace_id,
            total_ms=total_ms,
            stage_timings_ms=recorder.timings_ms,
            tokens=tokens,
            cost_usd=cost_usd,
            guardrail_events=deps.guardrail_events,
            model_name=model_name,
            history_messages=stored_messages,
        ),
    )
