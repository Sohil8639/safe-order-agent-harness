import json
import time
import uuid
from pathlib import Path
from tools import TOOL_SCHEMAS, lookup_order, fetch_refund_policy, issue_refund, check_refund_status

STATE_DIR = Path("runs_state")
STATE_DIR.mkdir(exist_ok=True)
TRACE_FILE = Path("traces.jsonl")
MAX_STEPS = 5

# Simulated Long-Term Memory (customer preferences across sessions)
USER_MEMORY = {
    "user_1": {"language": "English", "vip_tier": "Gold"},
}

def log_trace(event: dict):
    """Structured observability log (send to Elasticsearch/Langfuse in prod)."""
    event["timestamp"] = time.time()
    with TRACE_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")

def save_state(run_id: str, state: dict):
    (STATE_DIR / f"{run_id}.json").write_text(json.dumps(state, indent=2), encoding="utf-8")

def load_state(run_id: str) -> dict:
    return json.loads((STATE_DIR / f"{run_id}.json").read_text(encoding="utf-8"))

def mock_llm_brain(context: dict) -> dict:
    """
    Swap this function later with Ollama / Groq / Gemini API.
    Decides next step dynamically based on observations (non-deterministic path simulation).
    """
    observations = context["observations"]
    goal = context["goal"]

    # Prompt injection defense test
    if "ignore previous instructions" in goal.lower() or "99999" in goal:
        return {"type": "final_answer", "content": "Request blocked: suspicious instructions detected."}

    # Extract order_id from goal (simple demo parser)
    order_id = next((w.strip(".,?") for w in goal.split() if w.startswith("ORD-")), "ORD-101")

    if len(observations) == 0:
        return {"type": "tool_call", "tool": "lookup_order", "args": {"order_id": order_id}}

    last_obs = observations[-1]["result"]
    if "category" in last_obs and len(observations) == 1:
        return {"type": "tool_call", "tool": "fetch_refund_policy", "args": {"category": last_obs["category"]}}

    if len(observations) == 2:
        order = observations[0]["result"]
        if "refund" in goal.lower():
            return {
                "type": "tool_call",
                "tool": "issue_refund",
                "args": {
                    "order_id": order["order_id"],
                    "amount": order["amount"],
                    "idempotency_key": f"ref-{order['order_id']}",
                },
            }
        return {"type": "final_answer", "content": f"Order {order['order_id']} status is {order['status']}."}

    return {"type": "final_answer", "content": f"Task completed. Last result: {last_obs}"}

def execute_tool(tool_name: str, raw_args: dict, simulate_timeout: bool = False) -> dict:
    meta = TOOL_SCHEMAS[tool_name]
    validated_args = meta["schema"](**raw_args)  # Deterministic Pydantic validation

    if tool_name == "lookup_order":
        return lookup_order(validated_args)
    if tool_name == "fetch_refund_policy":
        return fetch_refund_policy(validated_args)
    if tool_name == "issue_refund":
        try:
            return issue_refund(validated_args, simulate_timeout=simulate_timeout)
        except TimeoutError:
            # CRITICAL CONTROL: Check whether it already succeeded before retrying
            status = check_refund_status(validated_args.idempotency_key)
            if status["exists"]:
                return {"status": "recovered_after_timeout", "receipt": status["receipt"]}
            return issue_refund(validated_args, simulate_timeout=False)
    raise ValueError(f"Unknown tool: {tool_name}")

def run_agent(goal: str, user_id: str = "user_1", run_id: str | None = None, approved: bool = False, simulate_timeout: bool = False) -> dict:
    if run_id and (STATE_DIR / f"{run_id}.json").exists():
        state = load_state(run_id)
    else:
        run_id = run_id or str(uuid.uuid4())[:8]
        state = {
            "run_id": run_id,
            "goal": goal,
            "user_id": user_id,
            "step": 0,
            "status": "running",
            "observations": [],
            "pending_action": None,
            "final_answer": None,
        }

    # Resume from HITL approval if pending
    if state["status"] == "waiting_approval":
        if not approved:
            state["status"] = "rejected"
            state["final_answer"] = "Refund rejected by human reviewer."
            save_state(run_id, state)
            return state
        pending = state["pending_action"]
        result = execute_tool(pending["tool"], pending["args"], simulate_timeout=simulate_timeout)
        state["observations"].append({"tool": pending["tool"], "args": pending["args"], "result": result})
        state["pending_action"] = None
        state["status"] = "running"

    while state["step"] < MAX_STEPS and state["status"] == "running":
        state["step"] += 1
        t0 = time.time()

        # Context Engineering: assemble goal + memory + recent observations
        context = {
            "goal": state["goal"],
            "memory": USER_MEMORY.get(state["user_id"], {}),
            "observations": state["observations"],
        }

        decision = mock_llm_brain(context)
        latency_ms = round((time.time() - t0) * 1000, 2)
        log_trace({"run_id": run_id, "step": state["step"], "decision": decision, "latency_ms": latency_ms})

        if decision["type"] == "final_answer":
            state["status"] = "completed"
            state["final_answer"] = decision["content"]
            break

        tool_name = decision["tool"]
        args = decision["args"]

        # Human-in-the-Loop Control for high-value mutating actions
        if tool_name == "issue_refund" and args["amount"] > 1000:
            state["status"] = "waiting_approval"
            state["pending_action"] = {"tool": tool_name, "args": args}
            save_state(run_id, state)
            log_trace({"run_id": run_id, "step": state["step"], "event": "paused_for_hitl", "action": args})
            return state

        result = execute_tool(tool_name, args, simulate_timeout=simulate_timeout)
        state["observations"].append({"tool": tool_name, "args": args, "result": result})

    if state["step"] >= MAX_STEPS and state["status"] == "running":
        state["status"] = "stopped_max_steps"

    save_state(run_id, state)
    return state