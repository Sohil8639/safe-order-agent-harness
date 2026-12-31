from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass
class VerificationReport:
    passed: bool
    reasons: list[str]
    revised_answer: str


_AMOUNT_RE = re.compile(r"\b(?:amount|refund)[^\d]{0,15}(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_CITATION_RE = re.compile(r"[A-Za-z0-9_-]+\.md#[a-z0-9-]+", re.IGNORECASE)


def verify_triage_response(
    answer: str,
    *,
    tool_trajectory: list[str],
    policy_grounded: bool | None = None,
    hitl_threshold: float = 1000.0,
) -> VerificationReport:
    """
    Critic/verifier pass checking trajectory prerequisites, citations,
    and HITL threshold alignment before finalizing an agent response.
    """
    reasons: list[str] = []
    lower = answer.lower()

    # 1. Refund/eligibility claims should have inspected order state first
    mentions_refund_decision = any(k in lower for k in ("refund", "eligible", "approve"))
    if mentions_refund_decision and "lookup_order" not in tool_trajectory:
        reasons.append("missing_lookup_order_prerequisite")

    # 2. Policy grounding check
    if policy_grounded is False and "grounded=false" not in lower and "no policy" not in lower:
        reasons.append("ungrounded_policy_claim")
    if policy_grounded is True and not _CITATION_RE.search(answer):
        reasons.append("missing_policy_citation")

    # 3. HITL threshold check on mentioned amounts
    amounts = [float(m.group(1)) for m in _AMOUNT_RE.finditer(answer)]
    high_amount = max(amounts, default=0.0) > hitl_threshold
    if high_amount and not any(k in lower for k in ("approval", "hitl", "manual", "paused", "blocked")):
        reasons.append("high_value_missing_hitl_disclosure")

    if not reasons:
        return VerificationReport(passed=True, reasons=[], revised_answer=answer)

    # Deterministic handoff/revision note for the critic pass
    flagged = ", ".join(reasons)
    revised = (
        f"{answer.rstrip()} "
        f"[Critic Review Escalation: flagged ({flagged}); route to specialist/reviewer before final settlement.]"
    )
    return VerificationReport(passed=False, reasons=reasons, revised_answer=revised)


def build_handoff_payload(
    *,
    target_agent: str,
    reason: str,
    order_id: str | None,
    trajectory: list[str],
) -> dict[str, Any]:
    return {
        "handoff_to": target_agent,
        "reason": reason,
        "order_id": order_id,
        "trajectory_so_far": list(trajectory),
    }