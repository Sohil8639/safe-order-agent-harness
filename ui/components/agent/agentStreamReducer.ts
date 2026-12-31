export interface RouteDecision {
  intent: "fast_lookup" | "policy_only" | "agent_workflow" | string;
  order_id: string | null;
  category: string | null;
  reason: string;
}

export interface RunMetricsSummary {
  model: string;
  steps: number;
  elapsed_ms: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
  tool_trajectory: string[];
  blocked_events: string[];
}

export interface CriticHandoffPayload {
  handoff_to: string;
  reason: string;
  order_id: string | null;
  trajectory_so_far: string[];
}

export type AgentSseEvent =
  | { step: number; event: "routed"; decision: RouteDecision; run_id?: string }
  | { step: number; event: "calling_llm"; run_id?: string }
  | { step: number; event: "tool_requested"; tool: string; args: Record<string, unknown>; run_id?: string }
  | { step: number; event: "tool_result"; tool: string; result: Record<string, unknown>; run_id?: string }
  | { step: number; event: "indirect_injection_blocked"; tool?: string; run_id?: string }
  | { step: number; event: "blocked_unauthorized"; role: string; tool: string; run_id?: string }
  | { step: number; event: "paused_for_hitl"; tool: string; args: Record<string, unknown>; run_id?: string }
  | {
      step: number;
      event: "paused_for_sync";
      tool: string;
      reason: "missing_export" | "stale_snapshot" | string;
      source: string | null;
      kinds: string[];
      hint?: string;
      run_id?: string;
    }
  | { step: number; event: "resumed_after_sync"; run_id?: string }
  | { step: number; event: "critic_handoff"; handoff: CriticHandoffPayload; run_id?: string }
  | { step: number; event: "final_answer"; content: string; run_id?: string }
  | { step: number; event: "metrics"; metrics: RunMetricsSummary; run_id?: string };

export type TurnStatus =
  | "idle"
  | "streaming"
  | "blocked"
  | "awaiting_approval"
  | "paused_for_sync"
  | "completed";

export interface StepGroup {
  step: number;
  frames: AgentSseEvent[];
  callingLlmCount: number;
}

export interface GuardAlert {
  kind: "unauthorized" | "indirect_injection";
  step: number;
  role?: string;
  tool?: string;
}

export interface HitlPauseState {
  step: number;
  tool: string;
  args: Record<string, unknown>;
}

export interface SyncPauseState {
  step: number;
  tool: string;
  reason: string;
  source: string | null;
  kinds: string[];
  hint?: string;
}

export interface AgentTurnState {
  status: TurnStatus;
  syncPause: SyncPauseState | null;
  decision: RouteDecision | null;
  steps: Record<number, StepGroup>;
  stepOrder: number[];
  alerts: GuardAlert[];
  handoffs: CriticHandoffPayload[];
  hitl: HitlPauseState | null;
  finalAnswer: string | null;
  metrics: RunMetricsSummary | null;
}

export type AgentTurnAction =
  | { type: "RESET" }
  | { type: "STREAM_START" }
  | { type: "STREAM_END" }
  | { type: "RESOLVE_HITL" }
  | { type: "SSE_EVENT"; frame: AgentSseEvent };

export const initialAgentTurnState: AgentTurnState = {
  status: "idle",
  syncPause: null,
  decision: null,
  steps: {},
  stepOrder: [],
  alerts: [],
  handoffs: [],
  hitl: null,
  finalAnswer: null,
  metrics: null,
};

export function reduceAgentTurn(
  state: AgentTurnState,
  action: AgentTurnAction
): AgentTurnState {
  if (action.type === "RESET") return initialAgentTurnState;
  if (action.type === "STREAM_START") {
    return { ...initialAgentTurnState, status: "streaming" };
  }
  if (action.type === "STREAM_END") {
    // Stream closed without a terminal event (e.g. aborted or dropped).
    return state.status === "streaming" ? { ...state, status: "completed" } : state;
  }
  if (action.type === "RESOLVE_HITL") {
    return { ...state, hitl: null, status: "completed" };
  }

  const { frame } = action;
  const existingGroup = state.steps[frame.step] ?? {
    step: frame.step,
    frames: [],
    callingLlmCount: 0,
  };

  const nextGroup: StepGroup = {
    ...existingGroup,
    frames: [...existingGroup.frames, frame],
    callingLlmCount:
      existingGroup.callingLlmCount + (frame.event === "calling_llm" ? 1 : 0),
  };

  const stepOrder = state.steps[frame.step]
    ? state.stepOrder
    : [...state.stepOrder, frame.step].sort((a, b) => a - b);

  const next: AgentTurnState = {
    ...state,
    steps: { ...state.steps, [frame.step]: nextGroup },
    stepOrder,
  };

  switch (frame.event) {
    case "routed":
      return { ...next, decision: frame.decision };

    case "indirect_injection_blocked":
      return {
        ...next,
        alerts: [
          ...next.alerts,
          { kind: "indirect_injection", step: frame.step, tool: frame.tool },
        ],
      };

    case "blocked_unauthorized":
      return {
        ...next,
        status: "blocked",
        alerts: [
          ...next.alerts,
          {
            kind: "unauthorized",
            step: frame.step,
            role: frame.role,
            tool: frame.tool,
          },
        ],
      };

    case "paused_for_hitl":
      return {
        ...next,
        status: "awaiting_approval",
        hitl: { step: frame.step, tool: frame.tool, args: frame.args },
      };

    case "paused_for_sync":
      return {
        ...next,
        status: "paused_for_sync",
        syncPause: {
          step: frame.step,
          tool: frame.tool,
          reason: frame.reason,
          source: frame.source,
          kinds: frame.kinds,
          hint: frame.hint,
        },
      };

    case "resumed_after_sync":
      return { ...next, status: "streaming", syncPause: null };

    case "critic_handoff":
      return { ...next, handoffs: [...next.handoffs, frame.handoff] };

    case "final_answer":
      return {
        ...next,
        finalAnswer: frame.content,
        status: next.status === "streaming" ? "completed" : next.status,
      };

    case "metrics":
      return { ...next, metrics: frame.metrics };

    case "calling_llm":
    case "tool_requested":
    case "tool_result":
      return next;
  }
}
