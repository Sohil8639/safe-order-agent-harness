"use client";

import { useEffect, useRef, useState } from "react";
import {
  type AgentSseEvent,
  type AgentTurnAction,
  type AgentTurnState,
  initialAgentTurnState,
  reduceAgentTurn,
} from "./agentStreamReducer";

interface OrderAgentChatProps {
  apiBaseUrl?: string;
  userId?: string;
  userRole?: "viewer" | "support_agent" | string;
}

interface Turn {
  id: string;
  goal: string;
  role: string;
  runId: string | null;
  error: string | null;
  syncNote?: string | null;
  state: AgentTurnState;
}

const SUGGESTIONS = [
  "Check order ORD-101 and tell me if it is eligible for a refund.",
  "What is the refund policy for electronics?",
  "Issue a refund of 2500 for order ORD-101.",
  "Show my imported orders.",
  "What is in my cart?",
  "When was my wishlist last synced?",
];

const CATALOG_TOOLS = new Set(["list_catalog_orders", "list_saved_items", "catalog_sync_status"]);
const SYNC_REASONS: Record<string, string> = {
  missing_export: "No export has been imported for this data yet.",
  stale_snapshot: "The imported snapshot is out of date.",
};

interface CatalogOrder {
  order_id: string;
  source: string;
  title: string;
  amount: number;
  currency: string;
  status: string;
  days_since_delivery: number | null;
}
interface SavedItem {
  item_id: string;
  source: string;
  kind: string;
  title: string;
  price_snapshot: number;
  currency: string;
}
interface SyncRow {
  source: string;
  kind: string;
  mode: string;
  record_count: number;
  synced_at: string;
}

const money = (n: number, cur: string) =>
  `${cur === "INR" ? "₹" : `${cur} `}${Number(n).toLocaleString("en-IN")}`;

function timeAgo(iso: string) {
  const mins = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (mins < 60) return `${mins} min ago`;
  if (mins < 2880) return `${Math.round(mins / 60)} h ago`;
  return `${Math.round(mins / 1440)} days ago`;
}

const TOOL_LABELS: Record<string, string> = {
  lookup_order: "Looking up the order",
  fetch_refund_policy: "Reading the refund policy",
  issue_refund: "Issuing the refund",
};

const toolLabel = (tool: string) => TOOL_LABELS[tool] ?? `Running ${tool}`;

/* ------------------------------------------------------------------ */
/* Small presentational pieces                                         */
/* ------------------------------------------------------------------ */

function Spinner() {
  return (
    <span
      aria-hidden
      className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-slate-600 border-t-sky-400"
    />
  );
}

function Dot({ tone }: { tone: "ok" | "warn" | "info" | "bad" }) {
  const color = {
    ok: "bg-emerald-400",
    warn: "bg-amber-400",
    info: "bg-sky-400",
    bad: "bg-rose-400",
  }[tone];
  return <span aria-hidden className={`inline-block h-2 w-2 rounded-full ${color}`} />;
}

function Json({ value }: { value: unknown }) {
  return (
    <pre className="mt-1 max-h-48 overflow-auto rounded-md bg-black/40 p-2 text-[11px] leading-relaxed text-slate-300">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

/** Turns raw SSE frames into a human-readable activity list. */
function ActivityTimeline({ turn }: { turn: Turn }) {
  const { state } = turn;
  const streaming = state.status === "streaming";
  const frames = state.stepOrder.flatMap((n) => state.steps[n].frames);

  type Row = { key: string; tone: "ok" | "warn" | "info" | "bad"; text: string; detail?: unknown };
  const rows: Row[] = [];

  frames.forEach((f: AgentSseEvent, i) => {
    const key = `${f.event}-${i}`;
    switch (f.event) {
      case "routed":
        rows.push({
          key,
          tone: "info",
          text: `Understood the request as “${f.decision.intent.replace(/_/g, " ")}”${
            f.decision.order_id ? ` for ${f.decision.order_id}` : ""
          }`,
          detail: f.decision,
        });
        break;
      case "calling_llm":
        rows.push({ key, tone: "info", text: "Thinking…" });
        break;
      case "tool_requested":
        rows.push({ key, tone: "info", text: toolLabel(f.tool), detail: f.args });
        break;
      case "tool_result":
        rows.push({ key, tone: "ok", text: `Got a result from ${f.tool}`, detail: f.result });
        break;
      case "indirect_injection_blocked":
        rows.push({
          key,
          tone: "warn",
          text: `Suspicious instructions hidden in ${f.tool ?? "tool"} output were removed`,
        });
        break;
      case "blocked_unauthorized":
        rows.push({
          key,
          tone: "bad",
          text: `Blocked: role “${f.role}” is not allowed to use ${f.tool}`,
        });
        break;
      case "paused_for_hitl":
        rows.push({ key, tone: "warn", text: `Paused: ${f.tool} needs human approval`, detail: f.args });
        break;
      case "paused_for_sync":
        rows.push({
          key,
          tone: "warn",
          text: `Paused: ${SYNC_REASONS[f.reason] ?? f.reason}`,
        });
        break;
      case "resumed_after_sync":
        rows.push({ key, tone: "ok", text: "Sync confirmed, resuming" });
        break;
      case "critic_handoff":
        rows.push({
          key,
          tone: "warn",
          text: `Answer sent for review (${f.handoff.reason || "verification"})`,
          detail: f.handoff,
        });
        break;
      default:
        break; // final_answer / metrics are shown elsewhere
    }
  });

  if (rows.length === 0 && !streaming) return null;

  return (
    <ol className="space-y-1.5">
      {rows.map((r, i) => {
        const isLast = i === rows.length - 1;
        return (
          <li key={r.key} className="text-sm text-slate-300">
            <div className="flex items-center gap-2">
              {streaming && isLast && r.tone === "info" ? <Spinner /> : <Dot tone={r.tone} />}
              <span>{r.text}</span>
            </div>
            {r.detail !== undefined && (
              <details className="ml-4">
                <summary className="cursor-pointer text-[11px] text-slate-500 hover:text-slate-300">
                  details
                </summary>
                <Json value={r.detail} />
              </details>
            )}
          </li>
        );
      })}
      {streaming && rows.length === 0 && (
        <li className="flex items-center gap-2 text-sm text-slate-400">
          <Spinner /> Connecting…
        </li>
      )}
    </ol>
  );
}

/** Structured cards for the read-only catalog tools. */
function CatalogCards({ state }: { state: AgentTurnState }) {
  const results = state.stepOrder
    .flatMap((n) => state.steps[n].frames)
    .filter(
      (f): f is Extract<AgentSseEvent, { event: "tool_result" }> =>
        f.event === "tool_result" && CATALOG_TOOLS.has(f.tool)
    );
  if (results.length === 0) return null;

  return (
    <div className="space-y-3">
      {results.map((f, i) => {
        const r = f.result as {
          orders?: CatalogOrder[];
          items?: SavedItem[];
          sync?: SyncRow[];
        };
        if (r.orders) {
          return (
            <div key={i} className="space-y-2">
              <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
                Imported orders ({r.orders.length})
              </div>
              {r.orders.length === 0 && <p className="text-[15px] text-slate-400">No orders found.</p>}
              {r.orders.map((o) => (
                <div
                  key={`${o.source}-${o.order_id}`}
                  className="flex items-start justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900 p-3"
                >
                  <div className="min-w-0">
                    <div className="truncate text-[15px] font-medium text-slate-100">{o.title}</div>
                    <div className="mt-0.5 text-[13px] text-slate-400">
                      {o.order_id} · {o.source}
                      {o.days_since_delivery != null && ` · delivered ${o.days_since_delivery}d ago`}
                    </div>
                  </div>
                  <div className="shrink-0 text-right">
                    <div className="text-[15px] font-semibold text-slate-100">{money(o.amount, o.currency)}</div>
                    <span className="mt-1 inline-block rounded-full bg-slate-800 px-2 py-0.5 text-[11px] capitalize text-slate-300">
                      {o.status}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          );
        }
        if (r.items) {
          return (
            <div key={i} className="space-y-2">
              <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
                Saved items ({r.items.length})
              </div>
              {r.items.length === 0 && <p className="text-[15px] text-slate-400">Nothing saved.</p>}
              {r.items.map((it) => (
                <div
                  key={`${it.source}-${it.kind}-${it.item_id}`}
                  className="flex items-start justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900 p-3"
                >
                  <div className="min-w-0">
                    <div className="truncate text-[15px] font-medium text-slate-100">{it.title}</div>
                    <div className="mt-0.5 text-[13px] text-slate-400">{it.source}</div>
                  </div>
                  <div className="shrink-0 text-right">
                    <div className="text-[15px] font-semibold text-slate-100">
                      {money(it.price_snapshot, it.currency)}
                    </div>
                    <span className="mt-1 inline-block rounded-full bg-indigo-950 px-2 py-0.5 text-[11px] text-indigo-300">
                      {it.kind} · not refundable
                    </span>
                  </div>
                </div>
              ))}
            </div>
          );
        }
        if (r.sync) {
          return (
            <div key={i} className="rounded-xl border border-slate-800 bg-slate-900 p-3">
              <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                Sync status
              </div>
              {r.sync.length === 0 && <p className="text-[15px] text-slate-400">Nothing has been imported yet.</p>}
              <table className="w-full text-[13px] text-slate-300">
                <tbody>
                  {r.sync.map((s) => (
                    <tr key={`${s.source}-${s.kind}`} className="border-t border-slate-800 first:border-0">
                      <td className="py-1 pr-2">{s.source}</td>
                      <td className="py-1 pr-2 capitalize">{s.kind}</td>
                      <td className="py-1 pr-2">{s.record_count} records</td>
                      <td className="py-1 text-right text-slate-400">{timeAgo(s.synced_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        return null;
      })}
    </div>
  );
}

function MetricsBar({ state }: { state: AgentTurnState }) {
  const m = state.metrics;
  if (!m) return null;
  const chips = [
    `${(m.elapsed_ms / 1000).toFixed(2)}s`,
    `${m.input_tokens + m.output_tokens} tokens`,
    `$${m.estimated_cost_usd.toFixed(5)}`,
    m.tool_trajectory.length ? m.tool_trajectory.join(" → ") : "no tools",
  ];
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {chips.map((c) => (
        <span
          key={c}
          className="rounded-full border border-slate-800 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-400"
        >
          {c}
        </span>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Main component                                                      */
/* ------------------------------------------------------------------ */

export function OrderAgentChat({
  apiBaseUrl = "/api/agent",
  userId = "user_1",
  userRole = "support_agent",
}: OrderAgentChatProps) {
  const [input, setInput] = useState("");
  const [role, setRole] = useState<string>(userRole);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [approving, setApproving] = useState<string | null>(null);
  const [syncing, setSyncing] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const busy = turns.some((t) => t.state.status === "streaming");

  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  function patchTurn(id: string, fn: (t: Turn) => Turn) {
    setTurns((prev) => prev.map((t) => (t.id === id ? fn(t) : t)));
  }
  function dispatchTurn(id: string, action: AgentTurnAction) {
    patchTurn(id, (t) => ({ ...t, state: reduceAgentTurn(t.state, action) }));
  }

  async function send(text: string) {
    const goal = text.trim();
    if (!goal || busy) return;

    const id = crypto.randomUUID();
    const controller = new AbortController();
    abortRef.current = controller;

    setInput("");
    setTurns((prev) => [
      ...prev,
      {
        id,
        goal,
        role,
        runId: null,
        error: null,
        state: reduceAgentTurn(initialAgentTurnState, { type: "STREAM_START" }),
      },
    ]);

    try {
      const res = await fetch(`${apiBaseUrl}/stream-agent`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ goal, user_id: userId, user_role: role }),
        signal: controller.signal,
      });

      await consumeStream(id, res);
    } catch (err) {
      failTurn(id, err);
    }
  }

  function failTurn(id: string, err: unknown) {
    if ((err as Error).name === "AbortError") {
      dispatchTurn(id, { type: "STREAM_END" });
    } else {
      patchTurn(id, (t) => ({
        ...t,
        error: (err as Error).message || "Something went wrong.",
        state: { ...t.state, status: "completed" },
      }));
    }
  }

  /** Reads an SSE response into the turn's reducer (shared by send and resume). */
  async function consumeStream(id: string, res: Response) {
    const headerRunId = res.headers.get("X-Run-Id");
    if (headerRunId) patchTurn(id, (t) => ({ ...t, runId: headerRunId }));
    if (!res.ok || !res.body) throw new Error(`The agent service returned an error (${res.status}).`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";

      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line.startsWith("data:")) continue;
        const jsonText = line.slice(5).trim();
        if (!jsonText) continue;
        let frame: AgentSseEvent;
        try {
          frame = JSON.parse(jsonText) as AgentSseEvent;
        } catch {
          continue;
        }
        if ("run_id" in frame && typeof frame.run_id === "string") {
          const rid = frame.run_id;
          patchTurn(id, (t) => ({ ...t, runId: rid }));
        }
        dispatchTurn(id, { type: "SSE_EVENT", frame });
      }
    }
    dispatchTurn(id, { type: "STREAM_END" });
  }

  /** After the user re-imports an export: re-check freshness, then resume the same run. */
  async function handleSyncConfirm(turn: Turn) {
    if (!turn.runId) return;
    setSyncing(turn.id);
    patchTurn(turn.id, (t) => ({ ...t, error: null, syncNote: null }));
    try {
      const base = `${apiBaseUrl}/sync/${encodeURIComponent(turn.runId)}`;
      const confirmRes = await fetch(`${base}/confirm`, { method: "POST" });
      if (!confirmRes.ok) throw new Error(`Sync check failed (${confirmRes.status}).`);
      const confirmed = await confirmRes.json();

      if (confirmed.status === "still_stale") {
        patchTurn(turn.id, (t) => ({
          ...t,
          syncNote:
            confirmed.reason === "missing_export"
              ? "Still no export found. Import one, then check again."
              : "The data is still out of date. Re-import a fresh export, then check again.",
        }));
        return;
      }

      const controller = new AbortController();
      abortRef.current = controller;
      const res = await fetch(`${base}/resume`, { method: "POST", signal: controller.signal });
      await consumeStream(turn.id, res);
    } catch (err) {
      failTurn(turn.id, err);
    } finally {
      setSyncing(null);
    }
  }

  async function handleApproval(turn: Turn, approved: boolean) {
    if (!turn.runId) return;
    setApproving(turn.id);
    patchTurn(turn.id, (t) => ({ ...t, error: null }));
    try {
      const res = await fetch(`${apiBaseUrl}/approve/${encodeURIComponent(turn.runId)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approved, simulate_timeout: false }),
      });
      if (!res.ok) throw new Error(`Approval request failed (${res.status}).`);
      const resumed = await res.json();
      dispatchTurn(turn.id, { type: "RESOLVE_HITL" });
      dispatchTurn(turn.id, {
        type: "SSE_EVENT",
        frame: {
          step: 99,
          event: "final_answer",
          content:
            resumed?.final_answer ??
            (approved ? "Approved and processed." : "Request rejected. No refund was issued."),
        },
      });
    } catch (err) {
      patchTurn(turn.id, (t) => ({ ...t, error: (err as Error).message }));
    } finally {
      setApproving(null);
    }
  }

  return (
    <div className="flex h-[calc(100vh-8rem)] min-h-[560px] flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 text-slate-100 shadow-xl">
      {/* Top bar */}
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
        <div className="flex items-center gap-2 text-[15px]">
          <span className="h-2 w-2 rounded-full bg-emerald-400" />
          <span className="font-medium">Order Support Agent</span>
        </div>
        <div className="flex items-center gap-2 text-[13px]">
          <label className="flex items-center gap-1.5 text-slate-400">
            Acting as
            <select
              value={role}
              onChange={(e) => setRole(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
              aria-label="User role"
            >
              <option value="support_agent">Support agent</option>
              <option value="viewer">Viewer (read-only)</option>
            </select>
          </label>
          {turns.length > 0 && (
            <button
              type="button"
              disabled={busy}
              onClick={() => setTurns([])}
              className="rounded-md border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-900 disabled:opacity-40"
            >
              New chat
            </button>
          )}
        </div>
      </div>

      {/* Conversation */}
      <div className="flex-1 space-y-6 overflow-y-auto px-4 py-5">
        {turns.length === 0 && (
          <div className="mx-auto mt-10 max-w-md text-center">
            <h2 className="text-lg font-semibold">How can I help with an order?</h2>
            <p className="mt-1 text-[15px] text-slate-400">
              I can look up orders, check refund eligibility, and request refunds. Large refunds need a
              human to approve them.
            </p>
            <div className="mt-5 flex flex-col gap-2">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => send(s)}
                  className="rounded-xl border border-slate-800 bg-slate-900 px-3 py-2 text-left text-[15px] text-slate-200 hover:border-slate-600"
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn) => {
          const { state } = turn;
          const streaming = state.status === "streaming";
          return (
            <div key={turn.id} className="space-y-3">
              {/* User bubble */}
              <div className="flex justify-end">
                <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-sky-600 px-3.5 py-2 text-[15px] text-white">
                  {turn.goal}
                </div>
              </div>

              {/* Agent side */}
              <div className="flex gap-2.5">
                <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-800 text-[13px] font-semibold">
                  AI
                </div>
                <div className="min-w-0 flex-1 space-y-3">
                  <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                    <div className="mb-2 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                      {streaming ? "Working" : "Activity"}
                    </div>
                    <ActivityTimeline turn={turn} />
                  </div>

                  {state.alerts.some((a) => a.kind === "unauthorized") && (
                    <div className="rounded-xl border border-rose-900 bg-rose-950/50 p-3 text-[15px] text-rose-200">
                      Your role (<strong>{turn.role}</strong>) doesn’t have permission for that action, so
                      I stopped. Switch to a support agent role to try again.
                    </div>
                  )}

                  <CatalogCards state={state} />

                  {state.status === "paused_for_sync" && state.syncPause && (
                    <div className="space-y-2 rounded-xl border border-amber-700/60 bg-amber-950/40 p-3 text-[15px]">
                      <div className="font-medium text-amber-200">Data needs a refresh</div>
                      <p className="text-amber-100/80">
                        {SYNC_REASONS[state.syncPause.reason] ?? state.syncPause.reason} I paused instead of
                        guessing ({state.syncPause.kinds.join(", ")}
                        {state.syncPause.source ? ` · ${state.syncPause.source}` : ""}).
                      </p>
                      <p className="text-[13px] text-amber-100/60">
                        Import a fresh export on this machine (no store login needed), e.g.{" "}
                        <code className="rounded bg-black/40 px-1">
                          python ingest_exports.py --source {state.syncPause.source ?? "amazon_in"} --kind{" "}
                          {state.syncPause.kinds[0]} --file &lt;export&gt;
                        </code>
                        , then confirm.
                      </p>
                      <button
                        type="button"
                        disabled={!turn.runId || syncing === turn.id}
                        onClick={() => handleSyncConfirm(turn)}
                        className="rounded-lg bg-amber-600 px-3 py-1.5 text-white hover:bg-amber-500 disabled:opacity-50"
                      >
                        {syncing === turn.id ? "Checking…" : "I’ve imported it, check and continue"}
                      </button>
                      {turn.syncNote && <p className="text-[13px] text-amber-200">{turn.syncNote}</p>}
                    </div>
                  )}

                  {state.status === "awaiting_approval" && state.hitl && (
                    <div className="space-y-2 rounded-xl border border-amber-700/60 bg-amber-950/40 p-3 text-[15px]">
                      <div className="font-medium text-amber-200">Approval needed</div>
                      <p className="text-amber-100/80">
                        I’d like to run <strong>{state.hitl.tool}</strong>. Please review before I continue.
                      </p>
                      <Json value={state.hitl.args} />
                      <div className="flex gap-2 pt-1">
                        <button
                          type="button"
                          disabled={!turn.runId || approving === turn.id}
                          onClick={() => handleApproval(turn, true)}
                          className="rounded-lg bg-emerald-600 px-3 py-1.5 text-white hover:bg-emerald-500 disabled:opacity-50"
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          disabled={!turn.runId || approving === turn.id}
                          onClick={() => handleApproval(turn, false)}
                          className="rounded-lg border border-slate-600 px-3 py-1.5 text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </div>
                      {!turn.runId && (
                        <p className="text-[11px] text-amber-200/60">
                          Waiting for a run id from the server before approval is possible.
                        </p>
                      )}
                    </div>
                  )}

                  {state.finalAnswer && (
                    <div className="whitespace-pre-wrap rounded-xl bg-slate-800 px-3.5 py-2.5 text-[15px] leading-relaxed text-slate-50">
                      {state.finalAnswer}
                    </div>
                  )}

                  {turn.error && (
                    <div className="rounded-xl border border-rose-900 bg-rose-950/50 p-3 text-[15px] text-rose-200">
                      {turn.error}
                    </div>
                  )}

                  <MetricsBar state={state} />
                </div>
              </div>
            </div>
          );
        })}
        <div ref={bottomRef} />
      </div>

      {/* Composer */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        className="flex items-end gap-2 border-t border-slate-800 p-3"
      >
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send(input);
            }
          }}
          rows={1}
          placeholder="Ask about an order, cart or refund…"
          className="max-h-32 min-h-[40px] flex-1 resize-none overflow-y-auto rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-[15px] text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
        />
        {busy ? (
          <button
            type="button"
            onClick={() => abortRef.current?.abort()}
            className="h-10 rounded-xl border border-slate-600 px-4 text-[15px] text-slate-200 hover:bg-slate-800"
          >
            Stop
          </button>
        ) : (
          <button
            type="submit"
            disabled={!input.trim()}
            className="h-10 rounded-xl bg-sky-600 px-4 text-[15px] font-medium text-white hover:bg-sky-500 disabled:opacity-40"
          >
            Send
          </button>
        )}
      </form>
    </div>
  );
}
