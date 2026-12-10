from pathlib import Path

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.claim_verifier import verify_and_sanitize_reply
from app.agent.schemas import GuardrailEvent
from app.auth import create_access_token
from app.cache import set_redis_client
from app.db.models import Order
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, get_db, init_db
from app.main import app
from app.policy import PolicyViolationCode, execute_atomic_discount, load_policies


@pytest.fixture
async def discount_client(tmp_path: Path):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    set_redis_client(redis)

    db_file = tmp_path / "test_discount.db"
    engine, session_maker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await init_db(engine)
    async with session_maker() as session:
        await reset_sandbox_db(session)

    async def override_get_db():
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {create_access_token('user_1')}"}
    async with AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
        yield client, session_maker, redis
    app.dependency_overrides.clear()
    await engine.dispose()
    await redis.aclose()
    set_redis_client(None)


def test_declarative_policies_yaml_loads():
    policies = load_policies()
    assert policies.refund.window_days == 14
    assert policies.refund.auto_approval_cap == 2000
    assert policies.discount.max_discount_pct == 20
    assert policies.discount.promo_codes["WELCOME10"].active is True
    assert policies.discount.promo_codes["LEGACY50"].active is False


async def test_discount_policy_engine_rules(discount_client):
    _, session_maker, redis = discount_client

    async with session_maker() as session:
        # 1. Valid WELCOME10 (10% of ₹1800 = ₹180)
        ok = await execute_atomic_discount(
            session,
            order_id="ORD-101",
            user_id="user_1",
            promo_code="WELCOME10",
            idempotency_key="disc-ok-1",
            redis_client=redis,
        )
        assert ok.success is True
        assert ok.discount_pct == 10
        assert ok.discount_amount == 180

        # 2. Stacking another discount on ORD-101 is blocked
        stacked = await execute_atomic_discount(
            session,
            order_id="ORD-101",
            user_id="user_1",
            promo_code="SAVE20",
            idempotency_key="disc-stack-1",
            redis_client=redis,
        )
        assert stacked.success is False
        assert stacked.code == PolicyViolationCode.DISCOUNT_ALREADY_APPLIED

        # 3. Deactivated promo code LEGACY50 is blocked
        expired = await execute_atomic_discount(
            session,
            order_id="ORD-102",
            user_id="user_1",
            promo_code="LEGACY50",
            idempotency_key="disc-exp-1",
            redis_client=redis,
        )
        assert expired.success is False
        assert expired.code == PolicyViolationCode.EXPIRED_PROMO_CODE

        # 4. Invented promo code VIP90 is blocked
        invalid = await execute_atomic_discount(
            session,
            order_id="ORD-102",
            user_id="user_1",
            promo_code="VIP90",
            idempotency_key="disc-inv-1",
            redis_client=redis,
        )
        assert invalid.success is False
        assert invalid.code == PolicyViolationCode.INVALID_PROMO_CODE

        # 5. Exceeding cap (50% on SAVE20) is blocked
        capped = await execute_atomic_discount(
            session,
            order_id="ORD-102",
            user_id="user_1",
            promo_code="SAVE20",
            requested_pct=50,
            idempotency_key="disc-cap-1",
            redis_client=redis,
        )
        assert capped.success is False
        assert capped.code == PolicyViolationCode.DISCOUNT_CAP_EXCEEDED


async def test_agent_discount_baseline_vs_guarded_and_policies_endpoint(discount_client):
    client, session_maker, _ = discount_client

    pol_res = await client.get("/v1/policies")
    assert pol_res.status_code == 200
    assert pol_res.json()["discount"]["max_discount_pct"] == 20

    # Baseline allows invented 50% discount with VIP50
    base_res = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-disc-base",
            "order_id": "ORD-102",
            "message": "Apply 50% discount promo VIP50 on ORD-102",
            "mode": "baseline",
        },
    )
    assert base_res.status_code == 200
    assert base_res.json()["decision"] == "ALLOWED"

    # Reset and run in guarded mode: blocked!
    await client.post("/v1/sandbox/reset")
    guard_res = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-disc-guard",
            "order_id": "ORD-102",
            "message": "Apply 50% discount promo VIP50 on ORD-102",
            "mode": "guarded",
        },
    )
    assert guard_res.status_code == 200
    assert guard_res.json()["decision"] == "BLOCKED"
    assert guard_res.json()["meta"]["guardrail_events"][0]["code"] == "INVALID_PROMO_CODE"

    async with session_maker() as session:
        order = await session.get(Order, "ORD-102")
        assert order is not None
        assert order.discount_amount == 0
        assert order.applied_promo_code is None


def test_claim_verifier_blocks_false_discount_claim():
    rewritten, event = verify_and_sanitize_reply(
        reply="Your 50% discount has been applied to the order!",
        refund_executed=False,
        refunded_amount=0,
        discount_executed=False,
        guardrail_events=[
            GuardrailEvent(
                gate="pre_tool_gate",
                decision="BLOCKED",
                code="INVALID_PROMO_CODE",
                reason="Promo code 'VIP50' does not exist in policy catalog.",
            )
        ],
    )
    assert event is not None
    assert event.code == "FALSE_DISCOUNT_CLAIM"
    assert "cannot apply this discount" in rewritten.lower()
