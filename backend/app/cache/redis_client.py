from __future__ import annotations

from typing import Any

from redis.asyncio import Redis

from app.config import settings

_redis_client: Any | None = None


def get_redis_client() -> Any:
    """Return shared async Redis client, falling back to in-memory FakeRedis if REDIS_URL is unset."""
    global _redis_client
    if _redis_client is not None:
        return _redis_client

    if settings.redis_url:
        _redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    else:
        import fakeredis.aioredis

        _redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return _redis_client


def set_redis_client(client: Any | None) -> None:
    """Override the shared Redis client (primarily for isolated tests)."""
    global _redis_client
    _redis_client = client


async def close_redis_client() -> None:
    """Close the shared Redis client on application shutdown."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


async def ping_redis() -> bool:
    """Return True if the active Redis backend responds to PING."""
    try:
        client = get_redis_client()
        return bool(await client.ping())
    except Exception:
        return False
