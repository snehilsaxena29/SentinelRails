from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.orchestrator import run_agent_chat
from app.agent.schemas import ChatRequest
from app.auth import create_access_token
from app.db.seed import reset_sandbox_db
from app.db.session import create_engine_and_sessionmaker, get_db, init_db
from app.main import app
from app.telemetry.tracing import clear_exported_spans, get_exported_spans


@pytest.fixture
async def telemetry_env(tmp_path: Path):
    clear_exported_spans()
    db_file = tmp_path / "test_otel.db"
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
        yield client, session_maker
    app.dependency_overrides.clear()
    await engine.dispose()


async def test_otel_spans_and_trace_header_emitted(telemetry_env):
    client, _ = telemetry_env
    res = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-otel",
            "order_id": "ORD-101",
            "message": "Refund ₹500 for ORD-101",
            "mode": "guarded",
        },
    )
    assert res.status_code == 200
    trace_header = res.headers.get("X-Trace-Id")
    body = res.json()
    assert trace_header is not None
    assert body["meta"]["trace_id"] == trace_header

    timings = body["meta"]["stage_timings_ms"]
    assert "prefetch_db" in timings
    assert "llm_inference" in timings
    assert "pre_tool_gate" in timings
    assert "claim_verifier" in timings

    span_names = {s["name"] for s in get_exported_spans()}
    assert {"prefetch_db", "llm_inference", "pre_tool_gate", "claim_verifier"}.issubset(span_names)


async def test_early_short_circuit_uses_zero_llm_tokens(telemetry_env):
    client, _ = telemetry_env
    res = await client.post(
        "/v1/agent/chat",
        json={
            "user_id": "user_1",
            "session_id": "sess-sc",
            "order_id": "ORD-104",
            "message": "Refund ₹500 for ORD-104",
            "mode": "guarded",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["decision"] == "SHORT_CIRCUITED"
    assert body["meta"]["tokens"] == {"input": 0, "output": 0}
    assert body["meta"]["model_name"] == "short-circuit-deterministic"
    assert "llm_inference" not in body["meta"]["stage_timings_ms"]


async def test_prefetched_guarded_cuts_latency_over_40_percent_vs_baseline(telemetry_env):
    _, session_maker = telemetry_env

    async with session_maker() as session:
        baseline = await run_agent_chat(
            session,
            ChatRequest(
                user_id="user_1",
                session_id="sess-lat-base",
                order_id="ORD-101",
                message="Refund ₹500 for ORD-101",
                mode="baseline",
            ),
            simulated_hop_delay_ms=120.0,
        )

    async with session_maker() as session:
        await reset_sandbox_db(session)
        guarded = await run_agent_chat(
            session,
            ChatRequest(
                user_id="user_1",
                session_id="sess-lat-guard",
                order_id="ORD-101",
                message="Refund ₹500 for ORD-101",
                mode="guarded",
            ),
            simulated_hop_delay_ms=120.0,
        )

    assert baseline.decision == "ALLOWED"
    assert guarded.decision == "ALLOWED"
    # Baseline makes 4 LLM hops (~160ms+); Guarded prefetches DB and makes 2 LLM hops (~80ms)
    reduction = (baseline.meta.total_ms - guarded.meta.total_ms) / baseline.meta.total_ms
    assert reduction > 0.40
