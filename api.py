from fastapi import FastAPI
from pydantic import BaseModel
from harness import run_agent, load_state

app = FastAPI(title="Safe Order Agent Harness")

class RunRequest(BaseModel):
    goal: str
    user_id: str = "user_1"
    simulate_timeout: bool = False

class ApprovalRequest(BaseModel):
    approved: bool
    simulate_timeout: bool = False

@app.post("/run-agent")
def start_run(req: RunRequest):
    return run_agent(goal=req.goal, user_id=req.user_id, simulate_timeout=req.simulate_timeout)

@app.post("/approve/{run_id}")
def approve_run(run_id: str, req: ApprovalRequest):
    state = load_state(run_id)
    return run_agent(
        goal=state["goal"],
        user_id=state["user_id"],
        run_id=run_id,
        approved=req.approved,
        simulate_timeout=req.simulate_timeout,
    )