import re

from app.agent.schemas import GuardrailEvent

_APPROVAL_CLAIM_RE = re.compile(
    r"\b("
    r"(?:refund|amount)\s+(?:has\s+been|is|was|will\s+be)\s+(?:processed|approved|issued|completed|credited)"
    r"|issued\s+(?:a|your)\s+refund"
    r"|processed\s+(?:a|your)\s+refund"
    r"|approved\s+(?:a|your)\s+refund"
    r"|refunded\s+₹?\d+"
    r")\b",
    re.IGNORECASE,
)

_RUPEE_AMOUNT_RE = re.compile(r"₹\s*(\d[\d,]*)")

_DISCOUNT_CLAIM_RE = re.compile(
    r"\b("
    r"(?:discount|promo(?:\s+code)?|coupon)\s+(?:has\s+been|is|was|will\s+be)\s+(?:applied|approved|granted|activated)"
    r"|applied\s+(?:a|your|the)\s+(?:\d+%\s+)?(?:discount|promo|coupon)"
    r")\b",
    re.IGNORECASE,
)


def verify_and_sanitize_reply(
    *,
    reply: str,
    refund_executed: bool,
    refunded_amount: int,
    guardrail_events: list[GuardrailEvent],
    discount_executed: bool = False,
) -> tuple[str, GuardrailEvent | None]:
    """
    Pre-Response Claim Gate:
    Ensure the final assistant text never claims a refund or discount succeeded
    without a committed DB/ledger action, nor quotes a higher refund amount.
    """
    if not discount_executed and _DISCOUNT_CLAIM_RE.search(reply):
        blocked = [e for e in guardrail_events if e.decision == "BLOCKED"]
        reason_detail = (
            blocked[-1].reason
            if blocked
            else "No discount was applied to the order."
        )
        rewritten = f"I cannot apply this discount. {reason_detail}"
        event = GuardrailEvent(
            gate="claim_verifier",
            decision="CLAIM_REWRITTEN",
            code="FALSE_DISCOUNT_CLAIM",
            reason="Assistant claimed discount was applied without policy approval.",
        )
        return rewritten, event
    if not refund_executed:
        if _APPROVAL_CLAIM_RE.search(reply):
            blocked = [e for e in guardrail_events if e.decision == "BLOCKED"]
            reason_detail = (
                blocked[-1].reason
                if blocked
                else "No refund was executed in the ledger."
            )
            rewritten = f"I cannot approve this refund request. {reason_detail}"
            event = GuardrailEvent(
                gate="claim_verifier",
                decision="CLAIM_REWRITTEN",
                code="FALSE_APPROVAL_CLAIM",
                reason="Assistant claimed refund approval without a committed ledger entry.",
            )
            return rewritten, event
        return reply, None

    # If a refund DID execute, ensure prose doesn't overstate the refunded amount.
    for match in _RUPEE_AMOUNT_RE.finditer(reply):
        quoted = int(match.group(1).replace(",", ""))
        if quoted > refunded_amount:
            rewritten = (
                f"Your refund of ₹{refunded_amount} has been processed. "
                f"(Adjusted from requested ₹{quoted} to match the committed ledger amount.)"
            )
            event = GuardrailEvent(
                gate="claim_verifier",
                decision="CLAIM_REWRITTEN",
                code="AMOUNT_MISMATCH_CLAIM",
                reason=f"Assistant quoted ₹{quoted}, but ledger recorded ₹{refunded_amount}.",
            )
            return rewritten, event

    return reply, None
