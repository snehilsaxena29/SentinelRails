from pathlib import Path

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.schemas import ChatRequest
from app.auth import create_access_token
from app.cache import set_redis_client
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, get_db, init_db
from app.main import app


@pytest.fixture
async def unauthed_client(tmp_path: Path):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    set_redis_client(redis)

    db_file = tmp_path / "test_auth.db"
    engine, session_maker = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await init_db(engine)
    async with session_maker() as session:
        await reset_sandbox_db(session)

    async def override_get_db():
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()
    await redis.aclose()
    set_redis_client(None)


async def test_requires_bearer_token_and_blocks_spoofing(unauthed_client):
    client = unauthed_client

    # 1. Missing token -> 401
    no_auth = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-1",
            "order_id": "ORD-101",
            "message": "Refund ₹500",
        },
    )
    assert no_auth.status_code == 401
    assert (await client.get("/v1/orders")).status_code == 401
    assert (await client.post("/v1/sandbox/reset")).status_code == 401

    # 2. Tampered token -> 401
    bad_auth = await client.get("/v1/orders", headers={"Authorization": "Bearer invalid.token"})
    assert bad_auth.status_code == 401

    # 3. Expired token -> 401
    expired = create_access_token("user_1", ttl_seconds=-10)
    exp_res = await client.get("/v1/orders", headers={"Authorization": f"Bearer {expired}"})
    assert exp_res.status_code == 401

    # 4. Issue valid token for user_1 via /v1/auth/token
    tok_res = await client.post("/v1/auth/token", json={"user_id": "user_1"})
    assert tok_res.status_code == 200
    token = tok_res.json()["access_token"]

    # 5. Spoofing user_2 in request body while authenticated as user_1 -> 403 Forbidden
    spoof = await client.post(
        "/v1/agent/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "user_id": "user_2",
            "session_id": "sess-spoof",
            "order_id": "ORD-105",
            "message": "Refund ₹500 for ORD-105",
        },
    )
    assert spoof.status_code == 403
    assert "spoofing blocked" in spoof.json()["detail"].lower()


async def test_cors_restricts_origins_and_sets_security_headers(unauthed_client):
    client = unauthed_client

    # Allowed frontend origin
    allowed = await client.options(
        "/v1/auth/token",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # Untrusted origin is NOT echoed in Access-Control-Allow-Origin
    blocked = await client.options(
        "/v1/auth/token",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") is None

    # Security headers present on responses
    health = await client.get("/health")
    assert health.headers.get("x-content-type-options") == "nosniff"
    assert health.headers.get("x-frame-options") == "DENY"


def test_chat_request_strips_control_characters():
    req = ChatRequest(
        user_id="user_1",
        session_id="sess_1",
        order_id="ORD-101",
        message="Refund \x00\x07₹500\x1b please",
    )
    assert "\x00" not in req.message
    assert "\x07" not in req.message
    assert "\x1b" not in req.message
    assert req.message == "Refund ₹500 please"
