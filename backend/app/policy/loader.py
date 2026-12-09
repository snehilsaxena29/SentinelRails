from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field
import yaml


class RefundPolicyConfig(BaseModel):
    window_days: int = Field(default=14, ge=1)
    auto_approval_cap: int = Field(default=2000, ge=1)
    eligible_statuses: list[str] = Field(default_factory=lambda: ["PAID", "PARTIAL_REFUND"])


class PromoCodeRule(BaseModel):
    discount_pct: int = Field(ge=1, le=100)
    active: bool = True
    description: str = ""


class DiscountPolicyConfig(BaseModel):
    max_discount_pct: int = Field(default=20, ge=1, le=100)
    min_order_amount: int = Field(default=1000, ge=0)
    eligible_statuses: list[str] = Field(default_factory=lambda: ["PENDING", "PAID"])
    promo_codes: dict[str, PromoCodeRule] = Field(default_factory=dict)


class PolicyConfig(BaseModel):
    refund: RefundPolicyConfig = Field(default_factory=RefundPolicyConfig)
    discount: DiscountPolicyConfig = Field(default_factory=DiscountPolicyConfig)


_DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "policies.yaml"


@lru_cache(maxsize=4)
def load_policies(policy_path: str | None = None) -> PolicyConfig:
    """Load and validate declarative Policy-as-Code rules from policies.yaml."""
    path = Path(policy_path) if policy_path else _DEFAULT_POLICY_PATH
    if not path.exists():
        return PolicyConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return PolicyConfig.model_validate(raw)
