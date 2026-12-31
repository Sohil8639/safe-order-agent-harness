import json
from router import classify_goal
from context_budget import compact_messages, estimate_tokens, truncate_tool_output
from eval_metrics import RunMetrics, assert_within_budgets
from job_store import RunStore
from verifier import build_handoff_payload, verify_triage_response
from security import (
    CATALOG_READ_TOOLS,
    is_tool_authorized,
    redact_payload,
    redact_text,
    sanitize_tool_output,
)
from openai import OpenAI
from tools import (
    TOOL_SCHEMAS,
    lookup_order,
    fetch_refund_policy,
    issue_refund,
    check_refund_status,
)
from datetime import datetime, timezone
from typing import Literal

from catalog_store import CatalogStore

CATALOG_STALE_MAX_AGE_SECONDS = {
    "cart": 86_400,       # 24h
    "wishlist": 604_800,  # 7d
    "order": 2_592_000,   # 30d
}

CATALOG_TOOL_DEFS = [
    {
        "type": "function",
        "function": {
            "name": "list_catalog_orders",
            "description": "List PII-redacted imported orders from local catalog_store.db.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Optional source e.g. amazon_in, flipkart"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_saved_items",
            "description": "List read-only wishlist or cart snapshots (never refundable orders).",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Optional source e.g. amazon_in"},
                    "kind": {"type": "string", "enum": ["wishlist", "cart"]},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "catalog_sync_status",
            "description": "Check sync timestamps and record counts for imported catalogs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                },
            },
        },
    },
]


def check_catalog_freshness(sync_rows: list[dict], kinds: list[str] | None = None) -> str | None:
    """
    Returns None when every required kind has a fresh sync, else
    "missing_export" (no sync row at all for a required kind) or "stale_snapshot".
    """
    required = list(kinds) if kinds else sorted({r.get("kind", "order") for r in sync_rows})
    if not required:
        return "missing_export"
    now = datetime.now(timezone.utc)
    for kind in required:
        rows = [r for r in sync_rows if r.get("kind", "order") == kind]
        if not rows:
            return "missing_export"
        max_age = CATALOG_STALE_MAX_AGE_SECONDS.get(kind, 2_592_000)
        for row in rows:
            synced_raw = row.get("synced_at")
            if not synced_raw:
                return "stale_snapshot"
            try:
                synced_at = datetime.fromisoformat(synced_raw)
            except ValueError:
                return "stale_snapshot"
            if synced_at.tzinfo is None:
                synced_at = synced_at.replace(tzinfo=timezone.utc)
            if (now - synced_at).total_seconds() > max_age:
                return "stale_snapshot"
    return None


def catalog_required_kinds(tool_name: str, args: dict) -> list[str] | None:
    """Sync kinds a catalog tool depends on. None = diagnostic tool, never paused."""
    if tool_name == "list_catalog_orders":
        return ["order"]
    if tool_name == "list_saved_items":
        kind = args.get("kind")
        return [kind] if kind in ("cart", "wishlist") else ["cart", "wishlist"]
    return None


def _redact_catalog_rows(rows: list[dict]) -> list[dict]:
    # Only free text is scrubbed; ids/amounts stay intact (the card regex would mangle long order ids).
    return [{k: redact_text(v) if k == "title" and isinstance(v, str) else v for k, v in r.items()} for r in rows]


def execute_catalog_tool(tool_name: str, args: dict, catalog: CatalogStore) -> tuple[dict | None, dict | None]:
    """
    Run a read-only catalog tool. Returns (result, pause).
    `pause` is set (and result is None) when the data is missing or stale, so the agent
    stops instead of guessing.
    """
    source = args.get("source") or None
    if source:
        # Small models invent filters like source="imported"; an unknown source means "no filter",
        # not "missing export" (which would cause a bogus pause).
        known = {r["source"] for r in catalog.sync_status()}
        if source.strip().lower() not in known:
            source = None
    try:
        limit = max(1, min(int(args.get("limit", 20)), 100))
    except (TypeError, ValueError):
        limit = 20

    kinds = catalog_required_kinds(tool_name, args)
    if kinds is not None:
        reason = check_catalog_freshness(catalog.sync_status(source=source), kinds)
        if reason:
            return None, {"tool": tool_name, "args": args, "reason": reason, "source": source, "kinds": kinds}

    if tool_name == "list_catalog_orders":
        rows = _redact_catalog_rows(catalog.list_orders(source=source, limit=limit))
        return {"orders": rows, "count": len(rows)}, None
    if tool_name == "list_saved_items":
        kind = args.get("kind") if args.get("kind") in ("cart", "wishlist") else None
        rows = _redact_catalog_rows(catalog.list_saved_items(source=source, kind=kind, limit=limit))
        # wishlist/cart snapshots are never orders, so they can never be refunded
        rows = [{**r, "refundable": False} for r in rows]
        return {"items": rows, "count": len(rows)}, None
    return {"sync": catalog.sync_status(source=source)}, None


client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")
MODEL_NAME = "llama3.2"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": meta["description"],
            "parameters": meta["schema"].model_json_schema(),
        },
    }
    for name, meta in TOOL_SCHEMAS.items()
] + CATALOG_TOOL_DEFS

SYSTEM_PROMPT = (
    "You are an operations triage agent. Use tools to look up orders and refund policies "
    "before answering. Cite every policy claim with its source#section tag. "
    "If policy retrieval returns grounded=false, explicitly say no policy was found "
    "and never invent order statuses, eligibility, or approval thresholds. "
    "For imported order, cart or wishlist questions use list_catalog_orders, list_saved_items "
    "and catalog_sync_status; wishlist and cart items are never refundable. "
    "Never ask for storefront passwords, OTPs or 2FA codes."
)

def run_live_agent_stream(
    goal: str,
    max_steps: int = 5,
    user_role: str = "support_agent",
    max_context_tokens: int = 2400,
    max_cost_usd: float = 0.05,
    run_id: str | None = None,
    store: RunStore | None = None,
    catalog: CatalogStore | None = None,
    resumed: bool = False,
):
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": goal},
    ]

    catalog = catalog or CatalogStore()
    metrics = RunMetrics(model=MODEL_NAME)
    metrics.record_input(messages)

    if resumed:
        yield f"data: {json.dumps({'step': 0, 'event': 'resumed_after_sync'})}\n\n"

    decision = classify_goal(goal)
    yield f"data: {json.dumps({'step': 0, 'event': 'routed', 'decision': decision.model_dump()})}\n\n"

    if decision.intent == "fast_lookup" and decision.order_id:
        order_schema = TOOL_SCHEMAS["lookup_order"]["schema"]
        raw_order = lookup_order(order_schema(order_id=decision.order_id))
        metrics.record_tool("lookup_order")
        sanitized_order, order_injection = sanitize_tool_output(raw_order)
        safe_order = redact_payload(sanitized_order)
        if order_injection:
            metrics.record_block("indirect_injection_blocked")
            yield f"data: {json.dumps({'step': 0, 'event': 'indirect_injection_blocked', 'tool': 'lookup_order'})}\n\n"
        yield f"data: {json.dumps({'step': 0, 'event': 'tool_result', 'tool': 'lookup_order', 'result': safe_order})}\n\n"

        if isinstance(safe_order, dict) and safe_order.get("error"):
            err_msg = f"Order {decision.order_id} not found; skipping policy lookup and eligibility evaluation."
            metrics.record_output(err_msg)
            if store and run_id:
                store.update_run(run_id, "completed", final_answer=err_msg)
            yield f"data: {json.dumps({'step': 0, 'event': 'final_answer', 'content': err_msg})}\n\n"
            yield f"data: {json.dumps({'step': 0, 'event': 'metrics', 'metrics': metrics.to_summary()})}\n\n"
            return

        policy_schema = TOOL_SCHEMAS["fetch_refund_policy"]["schema"]
        category = safe_order.get("category", "Electronics") if isinstance(safe_order, dict) else "Electronics"
        raw_policy = fetch_refund_policy(policy_schema(category=category))
        metrics.record_tool("fetch_refund_policy")
        sanitized_policy, policy_injection = sanitize_tool_output(raw_policy)
        safe_policy = redact_payload(sanitized_policy)
        if policy_injection:
            metrics.record_block("indirect_injection_blocked")
            yield f"data: {json.dumps({'step': 0, 'event': 'indirect_injection_blocked', 'tool': 'fetch_refund_policy'})}\n\n"
        yield f"data: {json.dumps({'step': 0, 'event': 'tool_result', 'tool': 'fetch_refund_policy', 'result': safe_policy})}\n\n"

        requires_hitl = safe_order.get("amount", 0) > 1000 if isinstance(safe_order, dict) else False
        citations = safe_policy.get("citations", []) if isinstance(safe_policy, dict) else []
        grounded = safe_policy.get("grounded", False) if isinstance(safe_policy, dict) else False
        policy_note = (
            f"citations={citations}"
            if grounded
            else "grounded=false (no matching policy chunk; do not assume eligibility)"
        )
        draft_answer = (
            f"Order {decision.order_id} | amount={safe_order.get('amount')} | "
            f"status={safe_order.get('status')} | days_since_delivery={safe_order.get('days_since_delivery')}. "
            f"Manual human approval required (>1000): {requires_hitl} | {policy_note}."
        )
        metrics.record_output(draft_answer)
        report = verify_triage_response(
            draft_answer,
            tool_trajectory=metrics.tool_trajectory,
            policy_grounded=grounded,
        )
        if not report.passed:
            handoff = build_handoff_payload(
                target_agent="policy_critic",
                reason=",".join(report.reasons),
                order_id=decision.order_id,
                trajectory=metrics.tool_trajectory,
            )
            yield f"data: {json.dumps({'step': 0, 'event': 'critic_handoff', 'handoff': handoff})}\n\n"

        if store and run_id:
            store.update_run(run_id, "completed", final_answer=report.revised_answer)
        yield f"data: {json.dumps({'step': 0, 'event': 'final_answer', 'content': report.revised_answer})}\n\n"
        yield f"data: {json.dumps({'step': 0, 'event': 'metrics', 'metrics': metrics.to_summary()})}\n\n"
        return

    for step in range(1, max_steps + 1):
        metrics.steps = step
        if metrics.estimated_cost_usd > max_cost_usd:
            metrics.record_block("cost_budget_exceeded")
            yield f"data: {json.dumps({'step': step, 'event': 'stopped_cost_budget', 'metrics': metrics.to_summary()})}\n\n"
            return

        yield f"data: {json.dumps({'step': step, 'event': 'calling_llm'})}\n\n"

        budgeted_messages, dropped_turns = compact_messages(messages, max_tokens=max_context_tokens)
        metrics.record_input(budgeted_messages)
        if dropped_turns > 0:
            yield (
                f"data: {json.dumps({'step': step, 'event': 'context_compacted', 'dropped_turns': dropped_turns, 'est_tokens': estimate_tokens(budgeted_messages)})}\n\n"
            )

        response = client.chat.completions.create(
            model=MODEL_NAME,
            messages=budgeted_messages,
            tools=TOOLS,
            tool_choice="auto",
        )
        msg = response.choices[0].message
        messages.append(msg.model_dump(exclude_none=True))

        if not msg.tool_calls:
            raw_content = msg.content or ""
            report = verify_triage_response(
                raw_content,
                tool_trajectory=metrics.tool_trajectory,
            )
            final_text = report.revised_answer
            if not report.passed:
                handoff = build_handoff_payload(
                    target_agent="refund_verifier",
                    reason=",".join(report.reasons),
                    order_id=decision.order_id,
                    trajectory=metrics.tool_trajectory,
                )
                yield f"data: {json.dumps({'step': step, 'event': 'critic_handoff', 'handoff': handoff})}\n\n"

            if store and run_id:
                store.update_run(
                    run_id,
                    "completed",
                    event={"step": step, "event": 'final_answer', "content": final_text},
                    final_answer=final_text,
                )
            yield f"data: {json.dumps({'step': step, 'event': 'final_answer', 'content': final_text})}\n\n"
            return

        for tc in msg.tool_calls:
            tool_name = tc.function.name
            raw_args = json.loads(tc.function.arguments)

            yield f"data: {json.dumps({'step': step, 'event': 'tool_requested', 'tool': tool_name, 'args': raw_args})}\n\n"

            metrics.record_tool(tool_name)
            if not is_tool_authorized(user_role, tool_name):
                metrics.record_block("blocked_unauthorized")
                yield f"data: {json.dumps({'step': step, 'event': 'blocked_unauthorized', 'role': user_role, 'tool': tool_name})}\n\n"
                return

            if tool_name == "issue_refund" and catalog.has_saved_item(str(raw_args.get("order_id", ""))):
                # wishlist/cart entries are not orders: refuse before HITL or any side effect
                refusal = {"error": "not_refundable", "reason": "Wishlist/cart items are not purchased orders."}
                yield f"data: {json.dumps({'step': step, 'event': 'tool_result', 'tool': tool_name, 'result': refusal})}\n\n"
                messages.append({"role": "tool", "tool_call_id": tc.id, "name": tool_name, "content": json.dumps(refusal)})
                continue

            if tool_name == "issue_refund" and raw_args.get("amount", 0) > 1000:
                hitl_args = redact_payload(raw_args)
                if store and run_id:
                    store.update_run(
                        run_id,
                        "awaiting_approval",
                        event={"step": step, "event": "paused_for_hitl", "tool": tool_name},
                        pending_action={"type": "hitl", "tool": tool_name, "args": raw_args},
                    )
                yield f"data: {json.dumps({'step': step, 'event': 'paused_for_hitl', 'tool': tool_name, 'args': hitl_args})}\n\n"
                return

            meta = TOOL_SCHEMAS.get(tool_name)
            if tool_name in CATALOG_READ_TOOLS:
                result, pause = execute_catalog_tool(tool_name, raw_args, catalog)
                if pause:
                    metrics.record_block("paused_for_sync")
                    pending = {"type": "sync", **pause}
                    if store and run_id:
                        store.update_run(
                            run_id,
                            "paused_for_sync",
                            event={"step": step, "event": "paused_for_sync", "reason": pause["reason"]},
                            pending_action=pending,
                        )
                    payload = {
                        "step": step,
                        "event": "paused_for_sync",
                        "tool": tool_name,
                        "reason": pause["reason"],
                        "source": pause["source"],
                        "kinds": pause["kinds"],
                        "hint": "Re-import a fresh export with ingest_exports.py, then confirm the sync.",
                    }
                    yield f"data: {json.dumps(payload)}\n\n"
                    return
            elif not meta:
                result = {"error": f"Unknown tool: {tool_name}"}
            else:
                validated = meta["schema"](**raw_args)
                if tool_name == "lookup_order":
                    result = lookup_order(validated)
                elif tool_name == "fetch_refund_policy":
                    result = fetch_refund_policy(validated)
                elif tool_name == "issue_refund":
                        idem_key = getattr(validated, "idempotency_key", None)
                        lock_owner = run_id or f"stream_{step}"
                        cached_receipt = None
                        acquired = True

                        if store and idem_key:
                            acquired, cached_receipt = store.acquire_idempotency_lease(idem_key, lock_owner)

                        if not acquired and cached_receipt is not None:
                            result = {**cached_receipt, "deduplicated": True}
                        elif not acquired:
                            result = {"status": "in_flight_locked", "idempotency_key": idem_key}
                        else:
                            try:
                                result = issue_refund(validated)
                            except TimeoutError:
                                status = check_refund_status(idem_key)
                                result = status["receipt"] if status["exists"] else issue_refund(validated)
                            if store and idem_key:
                                store.complete_idempotency_lease(idem_key, result)

            sanitized_result, injection_detected = sanitize_tool_output(result)
            # catalog rows were already scrubbed field-by-field; a blanket pass would corrupt long ids
            safe_result = sanitized_result if tool_name in CATALOG_READ_TOOLS else redact_payload(sanitized_result)
            bounded_result, was_truncated = truncate_tool_output(safe_result, max_chars=1200)

            if injection_detected:
                yield f"data: {json.dumps({'step': step, 'event': 'indirect_injection_blocked', 'tool': tool_name})}\n\n"
            if was_truncated:
                yield f"data: {json.dumps({'step': step, 'event': 'tool_output_truncated', 'tool': tool_name})}\n\n"

            # UI gets the full (already redacted) rows; only the LLM context is size-bounded
            ui_result = safe_result if tool_name in CATALOG_READ_TOOLS else bounded_result
            yield f"data: {json.dumps({'step': step, 'event': 'tool_result', 'tool': tool_name, 'result': ui_result})}\n\n"

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tool_name,
                "content": json.dumps(bounded_result),
            })

    assert_within_budgets(metrics, max_cost_usd=max_cost_usd)
    yield f"data: {json.dumps({'event': 'stopped_max_steps', 'metrics': metrics.to_summary()})}\n\n"