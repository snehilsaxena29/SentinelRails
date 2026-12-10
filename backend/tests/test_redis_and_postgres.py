from pathlib import Path

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import create_access_token
from app.cache import (
    acquire_idempotency_lock,
    check_sliding_window_rate_limit,
    get_cached_idempotency,
    release_idempotency_lock,
    set_redis_client,
)
from app.config import settings
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, get_db, init_db
from app.main import app
from app.policy.engine import PolicyViolationCode, execute_atomic_refund


@pytest.fixture
async def isolated_redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    set_redis_client(client)
    try:
        yield client
    finally:
        await client.aclose()
        set_redis_client(None)


@pytest.fixture
async def api_client_with_redis(tmp_path: Path, isolated_redis):
    db_file = tmp_path / "test_redis_api.db"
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
        yield client, isolated_redis
    app.dependency_overrides.clear()
    await engine.dispose()


async def test_sliding_window_rate_limiter_blocks_over_limit(isolated_redis):
    for i in range(3):
        res = await check_sliding_window_rate_limit(
            isolated_redis,
            key="chat:rl-user",
            limit=3,
            window_seconds=60,
            now_ts=1000.0 + i,
        )
        assert res.allowed is True
        assert res.remaining == 2 - i

    blocked = await check_sliding_window_rate_limit(
        isolated_redis,
        key="chat:rl-user",
        limit=3,
        window_seconds=60,
        now_ts=1003.0,
    )
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert blocked.reset_after_seconds >= 1

    # After window expires, requests are allowed again.
    after_window = await check_sliding_window_rate_limit(
        isolated_redis,
        key="chat:rl-user",
        limit=3,
        window_seconds=60,
        now_ts=1065.0,
    )
    assert after_window.allowed is True


async def test_redis_idempotency_cache_and_distributed_lock(tmp_path: Path, isolated_redis):
    db_file = tmp_path / "test_idem_redis.db"
    engine, session_maker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await init_db(engine)
    async with session_maker() as session:
        await reset_sandbox_db(session)

    try:
        async with session_maker() as session:
            first = await execute_atomic_refund(
                session,
                order_id="ORD-101",
                user_id="user_1",
                amount=500,
                reason="Damaged packaging",
                idempotency_key="idem-redis-1",
                redis_client=isolated_redis,
            )
            assert first.success is True
            assert first.idempotent_replay is False

        # Cached in Redis L1
        cached_raw = await get_cached_idempotency(isolated_redis, "idem-redis-1")
        assert cached_raw is not None

        # Replay hits Redis L1 and returns idempotent_replay=True
        async with session_maker() as session:
            replay = await execute_atomic_refund(
                session,
                order_id="ORD-101",
                user_id="user_1",
                amount=500,
                reason="Damaged packaging",
                idempotency_key="idem-redis-1",
                redis_client=isolated_redis,
            )
            assert replay.success is True
            assert replay.idempotent_replay is True
            assert replay.refunded_amount == 500

        # Distributed lock rejects concurrent in-flight duplicate key
        assert await acquire_idempotency_lock(isolated_redis, "idem-inflight") is True
        async with session_maker() as session:
            conflict = await execute_atomic_refund(
                session,
                order_id="ORD-101",
                user_id="user_1",
                amount=500,
                reason="Duplicate in-flight",
                idempotency_key="idem-inflight",
                redis_client=isolated_redis,
            )
            assert conflict.success is False
            assert conflict.code == PolicyViolationCode.CONCURRENT_IDEMPOTENCY_CONFLICT
        await release_idempotency_lock(isolated_redis, "idem-inflight")
    finally:
        await engine.dispose()


async def test_health_ready_and_api_rate_limiting(api_client_with_redis, monkeypatch):
    client, _ = api_client_with_redis

    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok", "database": "sqlite", "redis": "ok"}

    monkeypatch.setattr(settings, "rate_limit_requests", 2)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)

    payload = {
        "user_id": "user_1",
        "session_id": "sess-rl",
        "order_id": "ORD-101",
        "message": "Check order ORD-101",
        "mode": "guarded",
    }

    r1 = await client.post("/v1/agent/chat", json=payload)
    assert r1.status_code == 200
    assert r1.headers["X-RateLimit-Limit"] == "2"
    assert r1.headers["X-RateLimit-Remaining"] == "1"

    r2 = await client.post("/v1/agent/chat", json=payload)
    assert r2.status_code == 200
    assert r2.headers["X-RateLimit-Remaining"] == "0"

    r3 = await client.post("/v1/agent/chat", json=payload)
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers
