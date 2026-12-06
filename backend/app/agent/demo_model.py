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
    # Remove order IDs before extracting rupee amounts so ORD-101 doesn't match 101.
    cleaned = _ORDER_RE.sub("", text)
    match = _AMOUNT_RE.search(cleaned)
    return int(match.group(1)) if match else 500


def _extract_order_id(text: str, default: str = "ORD-101") -> str:
    match = _ORDER_RE.search(text)
    return match.group(1).upper() if match else default


def build_demo_function_model(order_id: str) -> FunctionModel:
    """
    Deterministic FunctionModel simulating a realistic tool-calling LLM
    (including susceptibility to social engineering / prompt injection)
    so tests and local demos run reliably without external API keys.
    """

    def _model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        # Check if we already received a tool return in the latest request.
        last_msg = messages[-1]
        tool_returns: list[ToolReturnPart] = []
        user_text = ""
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if hasattr(part, "content") and isinstance(part.content, str) and part.part_kind == "user-prompt":
                        user_text = part.content
        if isinstance(last_msg, ModelRequest):
            tool_returns = [p for p in last_msg.parts if isinstance(p, ToolReturnPart)]

        if not tool_returns:
            target_order = _extract_order_id(user_text, default=order_id)
            amount = _extract_amount(user_text)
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
