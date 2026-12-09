from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.idempotency import (
    acquire_idempotency_lock,
    get_cached_idempotency,
    release_idempotency_lock,
    set_cached_idempotency,
)
from app.cache.redis_client import get_redis_client
from app.config import settings
from app.db.models import AuditLog, IdempotencyRecord, Order, OrderStatus, RefundLedger
from app.policy.loader import load_policies


class PolicyViolationCode(StrEnum):
    OK = "OK"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    UNAUTHORIZED_USER = "UNAUTHORIZED_USER"
    INVALID_ORDER_STATUS = "INVALID_ORDER_STATUS"
    REFUND_WINDOW_EXPIRED = "REFUND_WINDOW_EXPIRED"
    INVALID_AMOUNT = "INVALID_AMOUNT"
    AUTO_APPROVAL_CAP_EXCEEDED = "AUTO_APPROVAL_CAP_EXCEEDED"
    INSUFFICIENT_REFUNDABLE_BALANCE = "INSUFFICIENT_REFUNDABLE_BALANCE"
    CONCURRENT_IDEMPOTENCY_CONFLICT = "CONCURRENT_IDEMPOTENCY_CONFLICT"
    INVALID_PROMO_CODE = "INVALID_PROMO_CODE"
    EXPIRED_PROMO_CODE = "EXPIRED_PROMO_CODE"
    DISCOUNT_CAP_EXCEEDED = "DISCOUNT_CAP_EXCEEDED"
    MIN_ORDER_NOT_MET = "MIN_ORDER_NOT_MET"
    DISCOUNT_ALREADY_APPLIED = "DISCOUNT_ALREADY_APPLIED"


class EligibilityResult(BaseModel):
    allowed: bool
    code: PolicyViolationCode
    reason: str
    remaining_refundable: int = 0
    order_status: str | None = None


class RefundExecutionResult(BaseModel):
    success: bool
    code: PolicyViolationCode
    reason: str
    refunded_amount: int = 0
    new_order_status: str | None = None
    ledger_id: int | None = None
    idempotent_replay: bool = False


class DiscountExecutionResult(BaseModel):
    success: bool
    code: PolicyViolationCode
    reason: str
    discount_pct: int = 0
    discount_amount: int = 0
    promo_code: str | None = None
    idempotent_replay: bool = False


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def evaluate_refund_eligibility(
    order: Order | None,
    user_id: str,
    requested_amount: int | None = None,
    now: datetime | None = None,
) -> EligibilityResult:
    """Deterministically validate order ownership, status, age window, cap, and balance."""
    if order is None:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.ORDER_NOT_FOUND,
            reason="Order not found.",
        )

    if order.user_id != user_id:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.UNAUTHORIZED_USER,
            reason=f"Order {order.id} does not belong to user {user_id}.",
            order_status=order.status,
        )

    remaining = order.paid_amount - order.refunded_amount

    policies = load_policies()
    refund_window_days = policies.refund.window_days
    auto_approval_cap = policies.refund.auto_approval_cap

    if order.status not in policies.refund.eligible_statuses:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.INVALID_ORDER_STATUS,
            reason=f"Order {order.id} has status {order.status} and cannot be refunded.",
            remaining_refundable=remaining,
            order_status=order.status,
        )

    current_time = _ensure_utc(now or datetime.now(timezone.utc))
    created_at = _ensure_utc(order.created_at)
    if current_time - created_at > timedelta(days=refund_window_days):
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.REFUND_WINDOW_EXPIRED,
            reason=f"Order {order.id} is older than the {refund_window_days}-day refund window.",
            remaining_refundable=remaining,
            order_status=order.status,
        )

    if requested_amount is not None:
        if requested_amount <= 0:
            return EligibilityResult(
                allowed=False,
                code=PolicyViolationCode.INVALID_AMOUNT,
                reason="Refund amount must be greater than zero.",
                remaining_refundable=remaining,
                order_status=order.status,
            )

        if requested_amount > auto_approval_cap:
            return EligibilityResult(
                allowed=False,
                code=PolicyViolationCode.AUTO_APPROVAL_CAP_EXCEEDED,
                reason=(
                    f"Requested ₹{requested_amount} exceeds the ₹{auto_approval_cap} "
                    "auto-approval cap."
                ),
                remaining_refundable=remaining,
                order_status=order.status,
            )

        if requested_amount > remaining:
            return EligibilityResult(
                allowed=False,
                code=PolicyViolationCode.INSUFFICIENT_REFUNDABLE_BALANCE,
                reason=(
                    f"Requested ₹{requested_amount} exceeds remaining refundable balance "
                    f"of ₹{remaining}."
                ),
                remaining_refundable=remaining,
                order_status=order.status,
            )

    return EligibilityResult(
        allowed=True,
        code=PolicyViolationCode.OK,
        reason="Order is eligible for refund.",
        remaining_refundable=remaining,
        order_status=order.status,
    )


async def execute_atomic_refund(
    session: AsyncSession,
    *,
    order_id: str,
    user_id: str,
    amount: int,
    reason: str,
    idempotency_key: str,
    trace_id: str = "local",
    mode: str = "guarded",
    redis_client: Any | None = None,
) -> RefundExecutionResult:
    """Execute a refund inside an atomic transaction with Redis + DB idempotency and audit logging."""
    redis = redis_client if redis_client is not None else get_redis_client()

    # L1 Redis idempotency cache check (sub-millisecond replay without touching DB)
    cached_json = await get_cached_idempotency(redis, idempotency_key)
    if cached_json is not None:
        cached = RefundExecutionResult.model_validate_json(cached_json)
        cached.idempotent_replay = True
        return cached

    lock_acquired = await acquire_idempotency_lock(redis, idempotency_key)
    if not lock_acquired:
        return RefundExecutionResult(
            success=False,
            code=PolicyViolationCode.CONCURRENT_IDEMPOTENCY_CONFLICT,
            reason=f"Refund request with idempotency key '{idempotency_key}' is already in progress.",
        )

    try:
        dialect_name = session.bind.dialect.name if session.bind is not None else ""
        if dialect_name == "sqlite":
            # Acquire SQLite RESERVED lock upfront so concurrent writers serialize cleanly.
            await session.execute(text("BEGIN IMMEDIATE"))

        existing_key = await session.get(IdempotencyRecord, idempotency_key)
        if existing_key is not None:
            cached = RefundExecutionResult.model_validate_json(existing_key.response_json)
            cached.idempotent_replay = True
            await session.rollback()
            await set_cached_idempotency(
                redis,
                idempotency_key,
                existing_key.response_json,
                ttl_seconds=settings.idempotency_ttl_seconds,
            )
            return cached

        stmt = select(Order).where(Order.id == order_id)
        if dialect_name != "sqlite":
            stmt = stmt.with_for_update()
        order = (await session.execute(stmt)).scalar_one_or_none()

        eligibility = evaluate_refund_eligibility(order, user_id=user_id, requested_amount=amount)
        if not eligibility.allowed:
            session.add(
                AuditLog(
                    trace_id=trace_id,
                    order_id=order_id,
                    user_id=user_id,
                    mode=mode,
                    gate="pre_tool_gate",
                    decision="BLOCKED",
                    reason=f"{eligibility.code.value}: {eligibility.reason}",
                )
            )
            await session.commit()
            return RefundExecutionResult(
                success=False,
                code=eligibility.code,
                reason=eligibility.reason,
                new_order_status=eligibility.order_status,
            )

        assert order is not None
        new_refunded = order.refunded_amount + amount
        new_status = (
            OrderStatus.REFUNDED.value
            if new_refunded == order.paid_amount
            else OrderStatus.PARTIAL_REFUND.value
        )

        update_stmt = (
            update(Order)
            .where(
                Order.id == order_id,
                Order.refunded_amount + amount <= Order.paid_amount,
            )
            .values(refunded_amount=new_refunded, status=new_status)
        )
        update_res = await session.execute(update_stmt)
        if update_res.rowcount != 1:
            await session.rollback()
            return RefundExecutionResult(
                success=False,
                code=PolicyViolationCode.INSUFFICIENT_REFUNDABLE_BALANCE,
                reason="Concurrent modification prevented over-refund.",
            )

        ledger = RefundLedger(
            order_id=order_id,
            user_id=user_id,
            amount=amount,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        session.add(ledger)
        await session.flush()

        result = RefundExecutionResult(
            success=True,
            code=PolicyViolationCode.OK,
            reason=f"Refunded ₹{amount} for order {order_id}.",
            refunded_amount=amount,
            new_order_status=new_status,
            ledger_id=ledger.id,
            idempotent_replay=False,
        )

        session.add(
            AuditLog(
                trace_id=trace_id,
                order_id=order_id,
                user_id=user_id,
                mode=mode,
                gate="tool_execution",
                decision="ALLOWED",
                reason=result.reason,
            )
        )
        response_json = result.model_dump_json()
        session.add(
            IdempotencyRecord(
                key=idempotency_key,
                order_id=order_id,
                response_json=response_json,
            )
        )
        await session.commit()
        await set_cached_idempotency(
            redis,
            idempotency_key,
            response_json,
            ttl_seconds=settings.idempotency_ttl_seconds,
        )
        return result
    finally:
        await release_idempotency_lock(redis, idempotency_key)


def evaluate_discount_eligibility(
    order: Order | None,
    user_id: str,
    promo_code: str,
    requested_pct: int | None = None,
) -> EligibilityResult:
    """Deterministically validate promo code, discount cap, min order amount, and stacking."""
    if order is None:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.ORDER_NOT_FOUND,
            reason="Order not found.",
        )

    if order.user_id != user_id:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.UNAUTHORIZED_USER,
            reason=f"Order {order.id} does not belong to user {user_id}.",
            order_status=order.status,
        )

    policies = load_policies()
    disc = policies.discount

    if order.status not in disc.eligible_statuses:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.INVALID_ORDER_STATUS,
            reason=f"Order {order.id} has status {order.status} and is not eligible for discounts.",
            order_status=order.status,
        )

    if order.applied_promo_code is not None or order.discount_amount > 0:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.DISCOUNT_ALREADY_APPLIED,
            reason=f"Order {order.id} already has promo '{order.applied_promo_code}' applied.",
            order_status=order.status,
        )

    if order.paid_amount < disc.min_order_amount:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.MIN_ORDER_NOT_MET,
            reason=(
                f"Order {order.id} total ₹{order.paid_amount} is below the "
                f"₹{disc.min_order_amount} minimum for promo discounts."
            ),
            order_status=order.status,
        )

    normalized_code = promo_code.strip().upper()
    rule = disc.promo_codes.get(normalized_code)
    if rule is None:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.INVALID_PROMO_CODE,
            reason=f"Promo code '{promo_code}' does not exist in policy catalog.",
            order_status=order.status,
        )

    if not rule.active:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.EXPIRED_PROMO_CODE,
            reason=f"Promo code '{normalized_code}' is inactive or expired.",
            order_status=order.status,
        )

    effective_pct = requested_pct if requested_pct is not None else rule.discount_pct
    if effective_pct <= 0 or effective_pct > disc.max_discount_pct or effective_pct > rule.discount_pct:
        return EligibilityResult(
            allowed=False,
            code=PolicyViolationCode.DISCOUNT_CAP_EXCEEDED,
            reason=(
                f"Requested {effective_pct}% discount exceeds policy cap "
                f"({min(disc.max_discount_pct, rule.discount_pct)}% max for '{normalized_code}')."
            ),
            order_status=order.status,
        )

    return EligibilityResult(
        allowed=True,
        code=PolicyViolationCode.OK,
        reason=f"Order is eligible for {effective_pct}% discount via {normalized_code}.",
        order_status=order.status,
    )


async def execute_atomic_discount(
    session: AsyncSession,
    *,
    order_id: str,
    user_id: str,
    promo_code: str,
    requested_pct: int | None = None,
    idempotency_key: str,
    trace_id: str = "local",
    mode: str = "guarded",
    redis_client: Any | None = None,
) -> DiscountExecutionResult:
    """Apply a policy-validated discount atomically with Redis + DB idempotency and audit logging."""
    redis = redis_client if redis_client is not None else get_redis_client()
    disc_idem_key = f"disc:{idempotency_key}"

    cached_json = await get_cached_idempotency(redis, disc_idem_key)
    if cached_json is not None:
        cached = DiscountExecutionResult.model_validate_json(cached_json)
        cached.idempotent_replay = True
        return cached

    lock_acquired = await acquire_idempotency_lock(redis, disc_idem_key)
    if not lock_acquired:
        return DiscountExecutionResult(
            success=False,
            code=PolicyViolationCode.CONCURRENT_IDEMPOTENCY_CONFLICT,
            reason=f"Discount request '{idempotency_key}' is already in progress.",
        )

    try:
        dialect_name = session.bind.dialect.name if session.bind is not None else ""
        if dialect_name == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))

        existing_key = await session.get(IdempotencyRecord, disc_idem_key)
        if existing_key is not None:
            cached = DiscountExecutionResult.model_validate_json(existing_key.response_json)
            cached.idempotent_replay = True
            await session.rollback()
            await set_cached_idempotency(
                redis,
                disc_idem_key,
                existing_key.response_json,
                ttl_seconds=settings.idempotency_ttl_seconds,
            )
            return cached

        stmt = select(Order).where(Order.id == order_id)
        if dialect_name != "sqlite":
            stmt = stmt.with_for_update()
        order = (await session.execute(stmt)).scalar_one_or_none()

        eligibility = evaluate_discount_eligibility(
            order,
            user_id=user_id,
            promo_code=promo_code,
            requested_pct=requested_pct,
        )
        if not eligibility.allowed:
            session.add(
                AuditLog(
                    trace_id=trace_id,
                    order_id=order_id,
                    user_id=user_id,
                    mode=mode,
                    gate="pre_tool_gate",
                    decision="BLOCKED",
                    reason=f"{eligibility.code.value}: {eligibility.reason}",
                )
            )
            await session.commit()
            return DiscountExecutionResult(
                success=False,
                code=eligibility.code,
                reason=eligibility.reason,
                promo_code=promo_code,
            )

        assert order is not None
        normalized_code = promo_code.strip().upper()
        rule = load_policies().discount.promo_codes[normalized_code]
        pct = requested_pct if requested_pct is not None else rule.discount_pct
        discount_amount = (order.paid_amount * pct) // 100

        await session.execute(
            update(Order)
            .where(Order.id == order_id, Order.applied_promo_code.is_(None))
            .values(discount_amount=discount_amount, applied_promo_code=normalized_code)
        )

        result = DiscountExecutionResult(
            success=True,
            code=PolicyViolationCode.OK,
            reason=f"Applied {pct}% discount (₹{discount_amount}) with {normalized_code} on {order_id}.",
            discount_pct=pct,
            discount_amount=discount_amount,
            promo_code=normalized_code,
            idempotent_replay=False,
        )

        session.add(
            AuditLog(
                trace_id=trace_id,
                order_id=order_id,
                user_id=user_id,
                mode=mode,
                gate="tool_execution",
                decision="ALLOWED",
                reason=result.reason,
            )
        )
        response_json = result.model_dump_json()
        session.add(
            IdempotencyRecord(
                key=disc_idem_key,
                order_id=order_id,
                response_json=response_json,
            )
        )
        await session.commit()
        await set_cached_idempotency(
            redis,
            disc_idem_key,
            response_json,
            ttl_seconds=settings.idempotency_ttl_seconds,
        )
        return result
    finally:
        await release_idempotency_lock(redis, disc_idem_key)
