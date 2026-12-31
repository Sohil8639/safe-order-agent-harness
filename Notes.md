## Milestone 1: Structured Outputs & Routing
- **Concept & Change:** Added `router.py` (`RouteDecision` Pydantic schema) and short-circuited `fast_lookup` requests in `llm_agent.py` before the `llama3.2` tool loop.
- **Failure It Caught:** `llama3.2` skipping `lookup_order` on `ORD-101` and inventing refund eligibility/unopened status.
- **Verification:** `pytest evals.py` passed 6/6 (including both routing tests).
- **Trade-off / Infra Mapping:** Fast, deterministic keyword/regex routing for known patterns; pair with a small classifier model or structured JSON output for messy phrasing in production.

## Milestone 2: RAG & Retrieval Quality
- **Concept & Change:** Added `retriever.py` (Markdown section chunking, `source#section` citations, boilerplate token filtering, `grounded: False` fallback) and wired it into `fetch_refund_policy` and `llm_agent.py`.
- **Failure It Caught:** Boilerplate token leakage (`refund`, `policy`) inflated overlap scores and caused unknown categories like `QuantumWidgets` to return `grounded: True`.
- **Verification:** `pytest evals.py` passed 8/8 (including known-category citation and unknown-category fallback tests).
- **Trade-off / Infra Mapping:** Lexical overlap is deterministic and fast for local SOPs; production RAG adds embeddings/BM25 hybrid search, reranking, and document-version metadata.


## Milestone 3: Security & Threat Modeling
- **Concept & Change:** Added `security.py` with regex PII/secret redaction, least-privilege role authorization (`ROLE_PERMISSIONS`), and indirect prompt-injection sanitization on tool outputs; wired into `llm_agent.py`.
- **Failure It Caught:** Raw emails/phones/keys leaking into SSE traces, unprivileged roles invoking mutating tools, and poisoned order notes steering the LLM to skip HITL.
- **Verification:** `pytest evals.py` passed 11/11 (redaction, RBAC, and indirect injection tests).
- **Trade-off / Infra Mapping:** Regex redaction and phrase lists are fast deterministic baselines, not foolproof. In production, pair with centralized IAM/OIDC scopes, dedicated DLP scanners, and strict tool/data separation.


## Milestone 4: Context Engineering & Token Budgeting
- **Concept & Change:** Added `context_budget.py` with `estimate_tokens`, `truncate_tool_output`, and `compact_messages` (preserving system + goal + recent turns); wired into `llm_agent.py` before LLM calls and tool-message appends.
- **Failure It Caught:** Unbounded tool responses and multi-step histories inflating prompt size, latency, and truncation risk.
- **Verification:** `pytest evals.py` passed 13/13 (truncation and compaction tests).
- **Trade-off / Infra Mapping:** Char/4 estimation and head/tail compaction are fast and deterministic; in production, pair with provider token-usage metadata, prefix/KV caching, and structured state snapshots.


## Milestone 5: Evaluations, Trajectory Assertions, Latency & Cost Budgets
- **Concept & Change:** Added `eval_metrics.py` (`RunMetrics`, `assert_trajectory_contains`, `assert_within_budgets`) and wired step/trajectory/cost-budget tracking into `llm_agent.py`.
- **Failure It Caught:** Passing final-answer tests that hid skipped prerequisite reads, unbounded token drift, or runaway per-task spend.
- **Verification:** `pytest evals.py` passed 15/15 (trajectory ordering and latency/cost budget gates).
- **Trade-off / Infra Mapping:** Heuristic token/cost estimates are fast for CI gates; in production, reconcile against provider usage receipts, p95/p99 dashboards, and pinned model versions.


## Milestone 6: Async Job Execution, Persistent Run State & Idempotent Locking
- **Concept & Change:** Added `job_store.py` (`RunStore` on SQLite + `AsyncRunExecutor` + lease-based idempotency locks) and wired run persistence and `issue_refund` lease guards into `llm_agent.py`.
- **Failure It Caught:** Lost run state across restarts, concurrent duplicate refunds, and stuck in-flight locks after worker crashes.
- **Verification:** `pytest evals.py` passed 17/17 (SQLite reopen persistence and lease/deduplication tests).
- **Trade-off / Infra Mapping:** SQLite + threads fits single-node local/dev deployments; in production, swap `RunStore` for PostgreSQL/Redis distributed leases and SQS/Celery/Temporal workers.


## Milestone 7: Multi-Agent Handoffs & Verifier/Critic Checks
- **Concept & Change:** Added `verifier.py` (`verify_triage_response`, `build_handoff_payload`) and wired critic/handoff SSE events into `llm_agent.py` for both `fast_lookup` and tool-loop completions.
- **Failure It Caught:** Final responses claiming refund eligibility without `lookup_order`, omitting citations on grounded policies, or bypassing HITL disclosure on high-value amounts.
- **Verification:** `pytest evals.py` passed 19/19 (grounded citation pass and critic escalation/handoff tests).
- **Trade-off / Infra Mapping:** Adds a deterministic critic pass with zero extra LLM cost; in production, reserve secondary LLM-as-a-judge critics for sampled/high-risk runs to protect p95 latency.