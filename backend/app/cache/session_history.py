from __future__ import annotations

from typing import Any

from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelRequest


def _history_key(session_id: str) -> str:
    return f"session:history:{session_id}"


def _trim_messages(messages: list[ModelMessage], max_messages: int) -> list[ModelMessage]:
    """Trim history to at most max_messages, starting cleanly at a user-prompt request."""
    if len(messages) <= max_messages:
        return messages
    sliced = messages[-max_messages:]
    for idx, msg in enumerate(sliced):
        if isinstance(msg, ModelRequest) and any(
            getattr(part, "part_kind", None) == "user-prompt" for part in msg.parts
        ):
            return sliced[idx:]
    return sliced


async def load_session_history(redis: Any, session_id: str) -> list[ModelMessage]:
    """Load and deserialize PydanticAI conversation history for session_id from Redis."""
    if not session_id:
        return []
    raw = await redis.get(_history_key(session_id))
    if not raw:
        return []
    try:
        return list(ModelMessagesTypeAdapter.validate_json(raw))
    except Exception:
        return []


async def save_session_history(
    redis: Any,
    session_id: str,
    messages: list[ModelMessage],
    *,
    max_messages: int = 40,
    ttl_seconds: int = 3600,
) -> int:
    """Persist trimmed PydanticAI conversation history to Redis with TTL; returns stored count."""
    if not session_id:
        return 0
    trimmed = _trim_messages(messages, max_messages)
    payload = ModelMessagesTypeAdapter.dump_json(trimmed).decode("utf-8")
    await redis.set(_history_key(session_id), payload, ex=ttl_seconds)
    return len(trimmed)


async def clear_session_history(redis: Any, session_id: str) -> None:
    """Delete persisted conversation history for session_id."""
    if not session_id:
        return
    await redis.delete(_history_key(session_id))
