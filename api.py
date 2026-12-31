from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

import browser_agent
from browser_agent import domain_allowed
from catalog_store import CatalogStore
from security import is_tool_authorized
from harness import run_agent, load_state
from job_store import RunStore
from llm_agent import check_catalog_freshness, run_live_agent_stream
from tools import TOOL_SCHEMAS, check_refund_status, issue_refund

app = FastAPI(title="Safe Order Agent Harness")

run_store = RunStore()

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


class RunRequest(BaseModel):
    goal: str
    user_id: str = "user_1"
    user_role: str = "support_agent"
    max_steps: int = 5
    simulate_timeout: bool = False


class ApprovalRequest(BaseModel):
    approved: bool
    simulate_timeout: bool = False


@app.post("/run-agent")
def start_run(req: RunRequest):
    return run_agent(goal=req.goal, user_id=req.user_id, simulate_timeout=req.simulate_timeout)


def _settle_stream_hitl(run: dict, approved: bool) -> dict:
    """Approve/reject a refund that a streamed run paused on (>1000)."""
    run_id = run["run_id"]
    pending = run["pending_action"]
    if not approved:
        answer = "Request rejected by a human reviewer. No refund was issued."
        run_store.update_run(run_id, "rejected", event={"event": "hitl_rejected"}, final_answer=answer)
        return {"run_id": run_id, "status": "rejected", "final_answer": answer}

    try:
        validated = TOOL_SCHEMAS["issue_refund"]["schema"](**pending["args"])
    except ValidationError:
        answer = "Approved, but the refund arguments were invalid, so nothing was executed."
        run_store.update_run(run_id, "failed", event={"event": "hitl_invalid_args"}, final_answer=answer)
        return {"run_id": run_id, "status": "failed", "final_answer": answer}

    key = validated.idempotency_key
    acquired, cached = run_store.acquire_idempotency_lease(key, run_id)
    if not acquired and cached is not None:
        result = {**cached, "deduplicated": True}
    elif not acquired:
        result = {"status": "in_flight_locked", "idempotency_key": key}
    else:
        try:
            result = issue_refund(validated)
        except TimeoutError:
            status = check_refund_status(key)
            result = status["receipt"] if status["exists"] else issue_refund(validated)
        run_store.complete_idempotency_lease(key, result)

    answer = f"Approved. Refund of {validated.amount:g} for {validated.order_id}: {result.get('status')}."
    run_store.update_run(run_id, "completed", event={"event": "hitl_approved"}, final_answer=answer)
    return {"run_id": run_id, "status": "completed", "final_answer": answer, "result": result}


@app.post("/approve/{run_id}")
def approve_run(run_id: str, req: ApprovalRequest):
    run = run_store.get_run(run_id)
    if run:
        pending = run.get("pending_action") or {}
        if run["status"] != "awaiting_approval" or pending.get("type") != "hitl":
            raise HTTPException(status_code=409, detail=f"Run is '{run['status']}', not awaiting approval.")
        return _settle_stream_hitl(run, req.approved)

    try:
        state = load_state(run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Unknown run id.")
    return run_agent(
        goal=state["goal"],
        user_id=state["user_id"],
        run_id=run_id,
        approved=req.approved,
        simulate_timeout=req.simulate_timeout,
    )


@app.post("/stream-agent")
def stream_agent(req: RunRequest):
    run_id = uuid4().hex[:12]
    run_store.create_run(req.goal, user_role=req.user_role, run_id=run_id)
    run_store.update_run(run_id, "running")
    return StreamingResponse(
        run_live_agent_stream(
            req.goal,
            max_steps=req.max_steps,
            user_role=req.user_role,
            run_id=run_id,
            store=run_store,
        ),
        media_type="text/event-stream",
        headers={"X-Run-Id": run_id, **SSE_HEADERS},
    )


class BrowseRequest(BaseModel):
    instructions: str = Field(min_length=5, max_length=2000)
    source: str = Field(default="amazon_in", pattern=r"^[a-z0-9_]{2,30}$")
    kind: Literal["order", "wishlist", "cart"] = "order"
    start_url: str | None = None
    user_role: str = "support_agent"
    max_steps: int = Field(default=15, ge=1, le=30)


@app.post("/browse")
def browse_site(req: BrowseRequest):
    """Instruction-driven, read-only browsing of an allowlisted site. User logs in by hand."""
    if not is_tool_authorized(req.user_role, "browse_web"):
        raise HTTPException(status_code=403, detail=f"Role '{req.user_role}' may not browse.")
    if req.start_url and not domain_allowed(req.start_url):
        raise HTTPException(status_code=400, detail="start_url is not on the allowed domain list.")
    if browser_agent._browse_lock.locked():
        raise HTTPException(status_code=409, detail="A browsing session is already running.")
    return StreamingResponse(
        browser_agent.stream_browse(
            req.instructions, req.source, req.kind, start_url=req.start_url, max_steps=req.max_steps
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@app.get("/catalog/summary")
def catalog_summary():
    """What is stored locally per source/kind, with freshness. Read-only, PII-redacted data only."""
    store = CatalogStore()
    rows = store.sync_status()
    out = []
    for r in rows:
        reason = check_catalog_freshness([r], [r["kind"]])
        out.append({**r, "fresh": reason is None, "reason": reason})
    return {
        "sync": out,
        "orders": store.list_orders(limit=50),
        "saved_items": store.list_saved_items(limit=50),
    }


def _get_paused_run(run_id: str, allowed: set[str]) -> dict:
    run = run_store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Unknown run id.")
    if run["status"] not in allowed:
        raise HTTPException(status_code=409, detail=f"Run is '{run['status']}', expected one of {sorted(allowed)}.")
    return run


@app.post("/sync/{run_id}/confirm")
def confirm_catalog_sync(run_id: str, source: str | None = None):
    """Re-check freshness after the user re-imported an export. Does not resume by itself."""
    run = _get_paused_run(run_id, {"paused_for_sync", "ready_to_resume"})
    pending = run.get("pending_action") or {}
    store = CatalogStore()
    rows = store.sync_status(source=source or pending.get("source"))
    reason = check_catalog_freshness(rows, pending.get("kinds"))
    if reason:
        return {"run_id": run_id, "status": "still_stale", "reason": reason, "sync_status": rows}

    run_store.update_run(run_id, "ready_to_resume", event={"event": "sync_confirmed"})
    return {"run_id": run_id, "status": "ready_to_resume", "sync_status": rows}


@app.post("/sync/{run_id}/resume")
def resume_after_sync(run_id: str):
    """Re-run the paused goal under the same run id once the sync has been confirmed."""
    run = _get_paused_run(run_id, {"ready_to_resume"})
    run_store.update_run(run_id, "running", event={"event": "resumed"})
    return StreamingResponse(
        run_live_agent_stream(
            run["goal"],
            user_role=run["user_role"],
            run_id=run_id,
            store=run_store,
            resumed=True,
        ),
        media_type="text/event-stream",
        headers={"X-Run-Id": run_id, **SSE_HEADERS},
    )
