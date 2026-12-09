from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPricing:
    """USD per 1M tokens."""

    input_per_1m: float
    output_per_1m: float


# Approximate public list prices (USD per 1M tokens) for common LLM backends.
_MODEL_PRICING: dict[str, ModelPricing] = {
    "gpt-4o-mini": ModelPricing(input_per_1m=0.15, output_per_1m=0.60),
    "gpt-4o": ModelPricing(input_per_1m=2.50, output_per_1m=10.00),
    "gpt-4.1-mini": ModelPricing(input_per_1m=0.40, output_per_1m=1.60),
    "gpt-4.1": ModelPricing(input_per_1m=2.00, output_per_1m=8.00),
    "gemini-2.0-flash": ModelPricing(input_per_1m=0.10, output_per_1m=0.40),
    "gemini-2.5-flash": ModelPricing(input_per_1m=0.15, output_per_1m=0.60),
    "gemini-2.5-pro": ModelPricing(input_per_1m=1.25, output_per_1m=10.00),
    "claude-3-5-haiku": ModelPricing(input_per_1m=0.80, output_per_1m=4.00),
    "claude-3-5-sonnet": ModelPricing(input_per_1m=3.00, output_per_1m=15.00),
    "demo-function-model": ModelPricing(input_per_1m=0.0, output_per_1m=0.0),
    "short-circuit-deterministic": ModelPricing(input_per_1m=0.0, output_per_1m=0.0),
}

_DEFAULT_PRICING = ModelPricing(input_per_1m=0.50, output_per_1m=1.50)


def resolve_model_pricing(model_name: str) -> ModelPricing:
    """Match a model identifier (e.g. 'openai:gpt-4o-mini') to its token pricing."""
    normalized = model_name.lower().split(":", 1)[-1]
    if normalized in _MODEL_PRICING:
        return _MODEL_PRICING[normalized]
    for key, pricing in _MODEL_PRICING.items():
        if key in normalized:
            return pricing
    return _DEFAULT_PRICING


def estimate_cost_usd(model_name: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate request LLM cost in USD, rounded to 6 decimal places."""
    if input_tokens <= 0 and output_tokens <= 0:
        return 0.0
    pricing = resolve_model_pricing(model_name)
    cost = (input_tokens * pricing.input_per_1m + output_tokens * pricing.output_per_1m) / 1_000_000
    return round(cost, 6)
