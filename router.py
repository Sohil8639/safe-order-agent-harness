import re
from typing import Literal, Optional
from pydantic import BaseModel, Field


class RouteDecision(BaseModel):
    intent: Literal[
        "fast_lookup",          # Single deterministic read (e.g., check order ORD-101)
        "policy_only",          # Pure policy question, no order ID needed
        "agent_workflow",       # Multi-step reasoning or refund request -> tool loop
    ]
    order_id: Optional[str] = Field(
        default=None,
        description="Extracted order ID like ORD-101 if present",
    )
    category: Optional[str] = Field(
        default=None,
        description="Product category if mentioned (e.g., Electronics)",
    )
    reason: str


ORDER_ID_RE = re.compile(r"\bORD-\d+\b", re.IGNORECASE)


def classify_goal(goal: str) -> RouteDecision:
    """Fast deterministic router before hitting the LLM tool loop."""
    lower = goal.lower()
    match = ORDER_ID_RE.search(goal)
    order_id = match.group(0).upper() if match else None

    # Any refund execution or action word must go through the guarded agent/HITL path
    action_words = ("issue", "refund", "approve", "cancel", "process", "pay")
    if any(w in lower for w in action_words) and order_id and "eligible" not in lower:
        return RouteDecision(
            intent="agent_workflow",
            order_id=order_id,
            reason="Detected write/action intent on an order; routing to guarded tool loop.",
        )

    # Pure eligibility/status check with an order ID -> fast lookup (no LLM guessing)
    if order_id and any(w in lower for w in ("check", "status", "lookup", "eligible")):
        return RouteDecision(
            intent="fast_lookup",
            order_id=order_id,
            reason="Order ID + read/eligibility check detected; using deterministic lookup.",
        )

    # General policy question without an order ID
    if not order_id and "policy" in lower:
        category = "Electronics" if "electronic" in lower else None
        return RouteDecision(
            intent="policy_only",
            category=category,
            reason="Policy question without an order ID; skipping order lookup.",
        )

    # Fallback: anything ambiguous goes to the LLM tool loop
    return RouteDecision(
        intent="agent_workflow",
        order_id=order_id,
        reason="Ambiguous goal; falling back to LLM tool loop.",
    )