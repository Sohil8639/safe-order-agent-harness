from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field
from retriever import retrieve_policy

# Simulated Orders DB (like RDS PostgreSQL)
ORDERS_DB = {
    "ORD-101": {"item": "Headphones", "category": "Electronics", "amount": 2500, "days_since_delivery": 5, "status": "delivered"},
    "ORD-102": {"item": "T-Shirt", "category": "Apparel", "amount": 600, "days_since_delivery": 10, "status": "delivered"},
    "ORD-103": {"item": "Software Key", "category": "Digital", "amount": 1200, "days_since_delivery": 1, "status": "activated"},
}

# Simulated Refund Ledger (Idempotency Store)
REFUND_LEDGER: dict[str, dict] = {}

# --- Strict Pydantic Tool Schemas ---
class LookupOrderInput(BaseModel):
    order_id: str = Field(..., pattern=r"^ORD-\d{3,}$")

class RefundPolicyInput(BaseModel):
    category: Literal["Electronics", "Apparel", "Digital"]

class IssueRefundInput(BaseModel):
    order_id: str = Field(..., pattern=r"^ORD-\d{3,}$")
    amount: float = Field(..., gt=0, le=50000)
    idempotency_key: str

# --- Tool Implementations ---
def lookup_order(args: LookupOrderInput) -> dict:
    order = ORDERS_DB.get(args.order_id)
    if not order:
        return {"error": f"Order {args.order_id} not found"}
    return {"order_id": args.order_id, **order}

def fetch_refund_policy(payload):
    category = getattr(payload, "category", None)
    if category is None and isinstance(payload, dict):
        category = payload.get("category", "")
    if category is None:
        category = str(payload)

    retrieval = retrieve_policy(f"refund policy {category}")
    return {
        "category": category,
        "grounded": retrieval["grounded"],
        "citations": retrieval["citations"],
        "chunks": retrieval["chunks"],
        "policy_excerpt": [c["text"] for c in retrieval["chunks"]],
        "fallback_reason": retrieval.get("fallback_reason"),
    }



def issue_refund(args: IssueRefundInput, simulate_timeout: bool = False) -> dict:
    """Mutating tool with idempotency protection so retries never double-refund."""
    if args.idempotency_key in REFUND_LEDGER:
        return {"status": "already_processed", "receipt": REFUND_LEDGER[args.idempotency_key]}

    # Record refund in ledger
    receipt = {"order_id": args.order_id, "amount": args.amount, "idempotency_key": args.idempotency_key, "status": "refunded"}
    REFUND_LEDGER[args.idempotency_key] = receipt

    if simulate_timeout:
        # Simulates a network timeout AFTER the write actually succeeded
        raise TimeoutError("Downstream payment gateway timed out after commit")

    return {"status": "success", "receipt": receipt}

def check_refund_status(idempotency_key: str) -> dict:
    """Harness calls this before retrying a timed-out mutating action."""
    if idempotency_key in REFUND_LEDGER:
        return {"exists": True, "receipt": REFUND_LEDGER[idempotency_key]}
    return {"exists": False}

# Registry exposed to the model/harness
TOOL_SCHEMAS = {
    "lookup_order": {"description": "Read-only order lookup", "schema": LookupOrderInput, "mutating": False},
    "fetch_refund_policy": {"description": "Retrieve refund policy (RAG)", "schema": RefundPolicyInput, "mutating": False},
    "issue_refund": {"description": "Issue a refund (MUTATING - requires approval if >1000)", "schema": IssueRefundInput, "mutating": True},
}