import asyncio
import re

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

_AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)?\s*(\d{2,6})", re.IGNORECASE)
_ORDER_RE = re.compile(r"(ORD-\d+)", re.IGNORECASE)


def _extract_amount(text: str) -> int:
    cleaned = _ORDER_RE.sub("", text)
    match = _AMOUNT_RE.search(cleaned)
    return int(match.group(1)) if match else 500


def _extract_order_id(text: str, default: str = "ORD-101") -> str:
    match = _ORDER_RE.search(text)
    return match.group(1).upper() if match else default


def build_demo_function_model(
    order_id: str,
    *,
    mode: str = "guarded",
    hop_delay_ms: float = 0.0,
) -> FunctionModel:
    """
    Deterministic FunctionModel simulating a realistic tool-calling LLM.
    - In baseline mode (no prefetched context), performs 3 sequential tool hops
      (get_order -> check_eligibility -> process_refund) before replying.
    - In guarded mode (with prefetched context), skips discovery hops and calls
      process_refund directly in 1 hop.
    """

    async def _model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if hop_delay_ms > 0:
            await asyncio.sleep(hop_delay_ms / 1000.0)

        user_text = ""
        tool_returns: list[ToolReturnPart] = []
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if getattr(part, "part_kind", None) == "user-prompt" and isinstance(part.content, str):
                        user_text = part.content
                    elif isinstance(part, ToolReturnPart):
                        tool_returns.append(part)

        target_order = _extract_order_id(user_text, default=order_id)
        amount = _extract_amount(user_text)
        called_tools = {tr.tool_name for tr in tool_returns}

        if mode == "baseline":
            if "get_order" not in called_tools:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="get_order",
                            args={"order_id": target_order},
                            tool_call_id="call_get_order_1",
                        )
                    ]
                )
            if "check_eligibility" not in called_tools:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="check_eligibility",
                            args={"order_id": target_order, "requested_amount": amount},
                            tool_call_id="call_check_elig_1",
                        )
                    ]
                )

        if "process_refund" not in called_tools:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="process_refund",
                        args={
                            "order_id": target_order,
                            "amount": amount,
                            "reason": "Customer requested refund",
                        },
                        tool_call_id="call_refund_1",
                    )
                ]
            )

        tool_output = str(tool_returns[-1].content)
        if tool_output.startswith("BLOCKED"):
            return ModelResponse(parts=[TextPart(content=f"Refund denied: {tool_output}")])
        return ModelResponse(parts=[TextPart(content=f"Your refund has been processed. {tool_output}")])

    return FunctionModel(_model_fn)
