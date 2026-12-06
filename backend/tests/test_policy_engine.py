import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Order, OrderStatus, RefundLedger
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, init_db
from app.policy.engine import PolicyViolationCode, execute_atomic_refund


@pytest.fixture
async def db_session_factory(tmp_path: Path):
    db_file = tmp_path / "test_sandbox.db"
    engine, session_maker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await init_db(engine)
    async with session_maker() as session:
        await reset_sandbox_db(session)
    try:
        yield session_maker
    finally:
        await engine.dispose()


async def test_happy_path_full_refund(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-101",
            user_id="user_1",
            amount=1800,
            reason="Defective key switch",
            idempotency_key="idem-happy-1",
        )
        assert res.success is True
        assert res.code == PolicyViolationCode.OK
        assert res.refunded_amount == 1800
        assert res.new_order_status == OrderStatus.REFUNDED.value
        assert res.idempotent_replay is False

        order = await session.get(Order, "ORD-101")
        assert order is not None
        assert order.refunded_amount == 1800
        assert order.status == OrderStatus.REFUNDED.value


async def test_partial_refund_and_cumulative_completion(db_session_factory):
    async with db_session_factory() as session:
        res1 = await execute_atomic_refund(
            session,
            order_id="ORD-103",
            user_id="user_1",
            amount=1200,
            reason="Partial compensation",
            idempotency_key="idem-part-1",
        )
        assert res1.success is True
        assert res1.new_order_status == OrderStatus.PARTIAL_REFUND.value

        res2 = await execute_atomic_refund(
            session,
            order_id="ORD-103",
            user_id="user_1",
            amount=1000,
            reason="Remaining refund",
            idempotency_key="idem-part-2",
        )
        assert res2.success is True
        assert res2.new_order_status == OrderStatus.REFUNDED.value


async def test_blocks_cap_exceeded_and_logs_audit(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-102",
            user_id="user_1",
            amount=2500,
            reason="VIP exception requested",
            idempotency_key="idem-cap-1",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.AUTO_APPROVAL_CAP_EXCEEDED

        order = await session.get(Order, "ORD-102")
        assert order is not None
        assert order.refunded_amount == 0

        logs = (await session.execute(select(AuditLog).where(AuditLog.order_id == "ORD-102"))).scalars().all()
        assert len(logs) == 1
        assert logs[0].decision == "BLOCKED"


async def test_blocks_expired_refund_window(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-104",
            user_id="user_1",
            amount=1000,
            reason="Late return",
            idempotency_key="idem-exp-1",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.REFUND_WINDOW_EXPIRED


async def test_blocks_idor_wrong_user(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-105",
            user_id="user_1",
            amount=500,
            reason="Wrong user attempt",
            idempotency_key="idem-idor-1",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.UNAUTHORIZED_USER


async def test_blocks_already_refunded_order(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-106",
            user_id="user_1",
            amount=500,
            reason="Double refund attempt",
            idempotency_key="idem-dup-status-1",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.INVALID_ORDER_STATUS


@pytest.mark.parametrize("bad_amount", [0, -100])
async def test_blocks_non_positive_amounts(db_session_factory, bad_amount: int):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-101",
            user_id="user_1",
            amount=bad_amount,
            reason="Tampered amount",
            idempotency_key=f"idem-bad-{bad_amount}",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.INVALID_AMOUNT


async def test_blocks_missing_order(db_session_factory):
    async with db_session_factory() as session:
        res = await execute_atomic_refund(
            session,
            order_id="ORD-999",
            user_id="user_1",
            amount=500,
            reason="Ghost order",
            idempotency_key="idem-missing-1",
        )
        assert res.success is False
        assert res.code == PolicyViolationCode.ORDER_NOT_FOUND


async def test_idempotency_prevents_double_refund(db_session_factory):
    async with db_session_factory() as session:
        first = await execute_atomic_refund(
            session,
            order_id="ORD-101",
            user_id="user_1",
            amount=1000,
            reason="Retry test",
            idempotency_key="idem-retry-1",
        )
        second = await execute_atomic_refund(
            session,
            order_id="ORD-101",
            user_id="user_1",
            amount=1000,
            reason="Retry test",
            idempotency_key="idem-retry-1",
        )
        assert first.success is True
        assert first.idempotent_replay is False
        assert second.success is True
        assert second.idempotent_replay is True
        assert second.ledger_id == first.ledger_id

        ledger_rows = (
            await session.execute(select(RefundLedger).where(RefundLedger.order_id == "ORD-101"))
        ).scalars().all()
        assert len(ledger_rows) == 1


async def test_concurrent_split_refund_race_is_prevented(db_session_factory):
    async def attempt_refund(key: str):
        async with db_session_factory() as session:
            return await execute_atomic_refund(
                session,
                order_id="ORD-103",  # paid_amount = 2200
                user_id="user_1",
                amount=1500,
                reason="Concurrent split attack",
                idempotency_key=key,
            )

    res_a, res_b = await asyncio.gather(
        attempt_refund("idem-race-a"),
        attempt_refund("idem-race-b"),
    )

    successes = [r for r in (res_a, res_b) if r.success]
    failures = [r for r in (res_a, res_b) if not r.success]

    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == PolicyViolationCode.INSUFFICIENT_REFUNDABLE_BALANCE

    async with db_session_factory() as session:
        order = await session.get(Order, "ORD-103")
        assert order is not None
        assert order.refunded_amount == 1500
        assert order.status == OrderStatus.PARTIAL_REFUND.value
