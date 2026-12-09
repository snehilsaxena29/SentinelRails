from __future__ import annotations

from typing import Any


def _idem_value_key(key: str) -> str:
    return f"idem:val:{key}"


def _idem_lock_key(key: str) -> str:
    return f"idem:lock:{key}"


async def get_cached_idempotency(redis: Any, key: str) -> str | None:
    """Fetch a cached idempotent refund response JSON from Redis."""
    if not key:
        return None
    val = await redis.get(_idem_value_key(key))
    return str(val) if val is not None else None


async def set_cached_idempotency(
    redis: Any,
    key: str,
    response_json: str,
    ttl_seconds: int = 86400,
) -> None:
    """Store a serialized refund response in Redis with TTL."""
    if not key:
        return
    await redis.set(_idem_value_key(key), response_json, ex=ttl_seconds)


async def acquire_idempotency_lock(
    redis: Any,
    key: str,
    ttl_seconds: int = 30,
) -> bool:
    """Acquire a short-lived distributed NX lock for an in-flight idempotency key."""
    if not key:
        return True
    acquired = await redis.set(_idem_lock_key(key), "1", nx=True, ex=ttl_seconds)
    return bool(acquired)


async def release_idempotency_lock(redis: Any, key: str) -> None:
    """Release the distributed idempotency lock."""
    if not key:
        return
    await redis.delete(_idem_lock_key(key))
