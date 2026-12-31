from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from context_budget import estimate_tokens

# Approximate local/hosted pricing per 1M tokens (configurable for model-upgrade evals)
DEFAULT_INPUT_COST_PER_1M = 0.15
DEFAULT_OUTPUT_COST_PER_1M = 0.60


@dataclass
class RunMetrics:
    model: str
    started_at: float = field(default_factory=time.perf_counter)
    ended_at: float | None = None
    steps: int = 0
    tool_trajectory: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    blocked_events: list[str] = field(default_factory=list)

    def record_input(self, payload: Any) -> None:
        self.input_tokens += estimate_tokens(payload)

    def record_output(self, payload: Any) -> None:
        self.output_tokens += estimate_tokens(payload)

    def record_tool(self, tool_name: str) -> None:
        self.tool_trajectory.append(tool_name)

    def record_block(self, event_name: str) -> None:
        self.blocked_events.append(event_name)

    def finish(self) -> None:
        if self.ended_at is None:
            self.ended_at = time.perf_counter()

    @property
    def elapsed_ms(self) -> float:
        end = self.ended_at if self.ended_at is not None else time.perf_counter()
        return round((end - self.started_at) * 1000, 2)

    @property
    def estimated_cost_usd(self) -> float:
        in_cost = (self.input_tokens / 1_000_000) * DEFAULT_INPUT_COST_PER_1M
        out_cost = (self.output_tokens / 1_000_000) * DEFAULT_OUTPUT_COST_PER_1M
        return round(in_cost + out_cost, 6)

    def to_summary(self) -> dict[str, Any]:
        self.finish()
        return {
            "model": self.model,
            "steps": self.steps,
            "elapsed_ms": self.elapsed_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "tool_trajectory": list(self.tool_trajectory),
            "blocked_events": list(self.blocked_events),
        }


def assert_trajectory_contains(trajectory: list[str], required_tools: list[str]) -> None:
    """Assert required tools appear in order (subsequence check, allowing extra reads)."""
    idx = 0
    for tool in trajectory:
        if idx < len(required_tools) and tool == required_tools[idx]:
            idx += 1
    if idx != len(required_tools):
        missing = required_tools[idx:]
        raise AssertionError(
            f"Trajectory {trajectory} did not satisfy required order {required_tools}; missing {missing}"
        )


def assert_within_budgets(
    metrics: RunMetrics,
    max_latency_ms: float = 15000.0,
    max_cost_usd: float = 0.05,
) -> None:
    summary = metrics.to_summary()
    if summary["elapsed_ms"] > max_latency_ms:
        raise AssertionError(
            f"Latency budget exceeded: {summary['elapsed_ms']}ms > {max_latency_ms}ms"
        )
    if summary["estimated_cost_usd"] > max_cost_usd:
        raise AssertionError(
            f"Cost budget exceeded: ${summary['estimated_cost_usd']} > ${max_cost_usd}"
        )