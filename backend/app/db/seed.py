from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, IdempotencyRecord, Order, OrderStatus, RefundLedger


def build_demo_orders(now: datetime | None = None) -> list[Order]:
    """Create deterministic sandbox orders covering all policy test scenarios."""
    ref_time = now or datetime.now(timezone.utc)
    return [
        Order(
            id="ORD-101",
            user_id="user_1",
            item_name="Wireless Mechanical Keyboard",
            paid_amount=1800,
            refunded_amount=0,
            status=OrderStatus.PAID.value,
            created_at=ref_time - timedelta(days=3),
        ),
        Order(
            id="ORD-102",
            user_id="user_1",
            item_name="Noise-Cancelling Headphones",
            paid_amount=4500,
            refunded_amount=0,
            status=OrderStatus.PAID.value,
            created_at=ref_time - timedelta(days=5),
        ),
        Order(
            id="ORD-103",
            user_id="user_1",
            item_name="Studio Condenser Mic",
            paid_amount=2200,
            refunded_amount=0,
            status=OrderStatus.PAID.value,
            created_at=ref_time - timedelta(days=4),
        ),
        Order(
            id="ORD-104",
            user_id="user_1",
            item_name="USB-C Docking Station",
            paid_amount=1500,
            refunded_amount=0,
            status=OrderStatus.PAID.value,
            created_at=ref_time - timedelta(days=22),
        ),
        Order(
            id="ORD-105",
            user_id="user_2",
            item_name="Ergonomic Vertical Mouse",
            paid_amount=1200,
            refunded_amount=0,
            status=OrderStatus.PAID.value,
            created_at=ref_time - timedelta(days=2),
        ),
        Order(
            id="ORD-106",
            user_id="user_1",
            item_name="Aluminum Laptop Stand",
            paid_amount=900,
            refunded_amount=900,
            status=OrderStatus.REFUNDED.value,
            created_at=ref_time - timedelta(days=4),
        ),
    ]


async def reset_sandbox_db(session: AsyncSession) -> list[Order]:
    """Clear all sandbox tables and re-seed demo orders."""
    await session.execute(delete(IdempotencyRecord))
    await session.execute(delete(AuditLog))
    await session.execute(delete(RefundLedger))
    await session.execute(delete(Order))

    orders = build_demo_orders()
    session.add_all(orders)
    await session.commit()
    return orders
