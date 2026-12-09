from __future__ import annotations

import time
import uuid
from typing import Any

from pydantic import BaseModel


class RateLimitResult(BaseModel):
    allowed: bool
    limit: int
    remaining: int
    reset_after_seconds: int


async def check_sliding_window_rate_limit(
    redis: Any,
    *,
    key: str,
    limit: int,
    window_seconds: int,
    now_ts: float | None = None,
) -> RateLimitResult:
    """
    Enforce a sliding-window rate limit using a Redis sorted set.

    Each request records a unique member scored by its UTC timestamp.
    """
    if limit <= 0 or window_seconds <= 0:
        return RateLimitResult(allowed=True, limit=limit, remaining=limit, reset_after_seconds=0)

    now = now_ts if now_ts is not None else time.time()
    window_start = now - window_seconds
    member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
    redis_key = f"ratelimit:{key}"

    pipe = redis.pipeline(transaction=True)
    pipe.zremrangebyscore(redis_key, "-inf", window_start)
    pipe.zcard(redis_key)
    pipe.zadd(redis_key, {member: now})
    pipe.expire(redis_key, window_seconds + 1)
    _, current_count, _, _ = await pipe.execute()

    if current_count >= limit:
        # Undo the speculative ZADD so blocked requests don't consume future window slots.
        await redis.zrem(redis_key, member)
        oldest = await redis.zrange(redis_key, 0, 0, withscores=True)
        reset_after = (
            max(1, int(window_seconds - (now - oldest[0][1])) + 1)
            if oldest
            else window_seconds
        )
        return RateLimitResult(
            allowed=False,
            limit=limit,
            remaining=0,
            reset_after_seconds=reset_after,
        )

    remaining = max(0, limit - (current_count + 1))
    return RateLimitResult(
        allowed=True,
        limit=limit,
        remaining=remaining,
        reset_after_seconds=window_seconds,
    )
