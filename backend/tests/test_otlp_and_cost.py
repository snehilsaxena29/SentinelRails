from pathlib import Path

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import create_access_token
from app.cache import set_redis_client
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, get_db, init_db
from app.main import app
from app.telemetry import clear_exported_spans, estimate_cost_usd


@pytest.fixture
async def trace_api_client(tmp_path: Path):
    clear_exported_spans()
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    set_redis_client(redis)

    db_file = tmp_path / "test_otlp_trace.db"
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
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()
    await redis.aclose()
    set_redis_client(None)


def test_estimate_cost_usd_for_models():
    # gpt-4o-mini: $0.15/1M in, $0.60/1M out -> 1000 in + 500 out = 0.00015 + 0.0003 = 0.00045
    assert estimate_cost_usd("openai:gpt-4o-mini", 1000, 500) == 0.00045
    # gemini-2.5-flash: $0.15/1M in, $0.60/1M out
    assert estimate_cost_usd("google-gla:gemini-2.5-flash", 2000, 1000) == 0.0009
    # demo / deterministic models cost $0.0
    assert estimate_cost_usd("demo-function-model", 500, 200) == 0.0
    assert estimate_cost_usd("short-circuit-deterministic", 0, 0) == 0.0


async def test_trace_endpoint_returns_parent_child_spans_and_cost_attrs(trace_api_client):
    client = trace_api_client

    chat_res = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-trace-1",
            "order_id": "ORD-101",
            "message": "Please refund ₹500 for ORD-101",
            "mode": "guarded",
        },
    )
    assert chat_res.status_code == 200
    body = chat_res.json()
    trace_id = body["meta"]["trace_id"]
    assert body["meta"]["cost_usd"] == 0.0

    trace_res = await client.get(f"/v1/traces/{trace_id}")
    assert trace_res.status_code == 200
    trace_data = trace_res.json()
    assert trace_data["trace_id"] == trace_id
    assert trace_data["span_count"] >= 4

    span_names = [s["name"] for s in trace_data["spans"]]
    assert "http.POST /v1/agent/chat" in span_names
    assert "redis_rate_limit" in span_names
    assert "llm_inference" in span_names

    llm_span = next(s for s in trace_data["spans"] if s["name"] == "llm_inference")
    assert llm_span["parent_span_id"] is not None
    assert "llm.cost_usd" in llm_span["attributes"]
    assert "llm.tokens.prompt" in llm_span["attributes"]
    assert "llm.tokens.completion" in llm_span["attributes"]

    missing = await client.get("/v1/traces/00000000000000000000000000000000")
    assert missing.status_code == 404
