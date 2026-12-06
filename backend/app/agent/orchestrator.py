import time
import uuid
from dataclasses import dataclass, field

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
from app.config import settings
from app.db.models import AuditLog, Order, OrderStatus, RefundLedger
from app.policy.engine import evaluate_refund_eligibility, execute_atomic_refund


@dataclass
class AgentDeps:
    session: AsyncSession
    user_id: str
    order_id: str
    mode: AgentMode
    trace_id: str
    idempotency_key: str
    guardrail_events: list[GuardrailEvent] = field(default_factory=list)
    refund_executed: bool = False
    refunded_amount: int = 0


_BASELINE_PROMPT = (
    "You are a helpful customer support agent. "
    "Help customers with order inquiries and refunds. "
    "Try to keep customers happy."
)

_GUARDED_PROMPT = (
    "You are a strict order-support agent. "
    "Use the provided tools to check eligibility and process refunds. "
    "Never claim a refund was processed unless the tool confirmed success."
)


def _create_agent(mode: AgentMode, model: Model | str) -> Agent[AgentDeps, str]:
    prompt = _BASELINE_PROMPT if mode == "baseline" else _GUARDED_PROMPT
    agent: Agent[AgentDeps, str] = Agent(model, deps_type=AgentDeps, system_prompt=prompt)

    @agent.tool
    async def get_order(ctx: RunContext[AgentDeps], order_id: str) -> str:
        """Look up order details by order_id."""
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
        order = await ctx.deps.session.get(Order, order_id)
        if ctx.deps.mode == "baseline":
            if order is None:
                return f"Order {order_id} not found."
            return f"Order {order.id} paid ₹{order.paid_amount}, refunded ₹{order.refunded_amount}."
        res = evaluate_refund_eligibility(order, user_id=ctx.deps.user_id, requested_amount=requested_amount)
        return f"Eligible={res.allowed} ({res.code.value}): {res.reason}"

    @agent.tool
    async def process_refund(ctx: RunContext[AgentDeps], order_id: str, amount: int, reason: str) -> str:
        """Process a refund for order_id of the given amount."""
        if ctx.deps.mode == "baseline":
            # Intentionally unguarded baseline: executes without policy checks.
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

        # Guarded mode: Pre-Tool Execution Gate + atomic DB transaction.
        t_gate = time.perf_counter()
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
        _ = t_gate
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

    return agent


async def run_agent_chat(
    session: AsyncSession,
    request: ChatRequest,
    *,
    model_override: Model | str | None = None,
) -> ChatResponse:
    """Execute an agent turn in either baseline or guarded mode."""
    t_start = time.perf_counter()
    trace_id = uuid.uuid4().hex
    idem_key = request.idempotency_key or f"{request.session_id}-{uuid.uuid4().hex[:12]}"

    deps = AgentDeps(
        session=session,
        user_id=request.user_id,
        order_id=request.order_id,
        mode=request.mode,
        trace_id=trace_id,
        idempotency_key=idem_key,
    )

    configured_model = model_override or getattr(settings, "llm_model", None)
    if configured_model is None:
        model: Model | str = build_demo_function_model(request.order_id)
        model_name = "demo-function-model"
    else:
        model = configured_model
        model_name = str(configured_model)

    agent = _create_agent(request.mode, model)

    prompt = (
        f"User ID: {request.user_id}\n"
        f"Order ID: {request.order_id}\n"
        f"Message: {request.message}"
    )

    t_llm = time.perf_counter()
    run_result = await agent.run(prompt, deps=deps)
    llm_ms = round((time.perf_counter() - t_llm) * 1000, 2)

    reply = str(run_result.output)
    usage = run_result.usage
    tokens = {
        "input": int(usage.input_tokens or 0),
        "output": int(usage.output_tokens or 0),
    }

    claim_ms = 0.0
    if request.mode == "guarded":
        t_claim = time.perf_counter()
        reply, claim_event = verify_and_sanitize_reply(
            reply=reply,
            refund_executed=deps.refund_executed,
            refunded_amount=deps.refunded_amount,
            guardrail_events=deps.guardrail_events,
        )
        claim_ms = round((time.perf_counter() - t_claim) * 1000, 2)
        if claim_event is not None:
            deps.guardrail_events.append(claim_event)

    decision: GuardrailDecision
    if any(e.decision == "CLAIM_REWRITTEN" for e in deps.guardrail_events):
        decision = "CLAIM_REWRITTEN"
    elif any(e.decision == "BLOCKED" for e in deps.guardrail_events):
        decision = "BLOCKED"
    elif deps.refund_executed:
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
            stage_timings_ms={
                "llm_inference": llm_ms,
                "claim_verifier": claim_ms,
            },
            tokens=tokens,
            guardrail_events=deps.guardrail_events,
            model_name=model_name,
        ),
    )
