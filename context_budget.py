from __future__ import annotations

import json
from typing import Any


def estimate_tokens(value: Any) -> int:
    """Fast deterministic token estimate (~4 chars/token) for budgeting."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return max(1, (len(text) + 3) // 4)


def truncate_tool_output(payload: Any, max_chars: int = 1200) -> tuple[Any, bool]:
    """
    Bound tool output size before injecting it into LLM messages.
    Returns (bounded_payload, was_truncated).
    """
    serialized = json.dumps(payload, default=str)
    if len(serialized) <= max_chars:
        return payload, False

    keep_chars = max(200, max_chars - 120)
    clipped = serialized[:keep_chars]
    return {
        "truncated": True,
        "original_chars": len(serialized),
        "preview": clipped,
        "note": "Tool output exceeded context budget; inspect full record via deterministic lookup.",
    }, True


def compact_messages(
    messages: list[dict[str, Any]],
    max_tokens: int = 2400,
    keep_recent: int = 6,
) -> tuple[list[dict[str, Any]], int]:
    """
    Keep system + initial user goal, then retain recent turns within max_tokens.
    Collapses dropped middle turns into a single compact summary message.
    Returns (compacted_messages, dropped_count).
    """
    total_tokens = sum(estimate_tokens(m) for m in messages)
    if total_tokens <= max_tokens or len(messages) <= keep_recent + 2:
        return list(messages), 0

    head = messages[:2]  # system + original user goal
    tail = messages[-keep_recent:]
    middle = messages[2:-keep_recent]

    # Drop oldest middle messages until within budget
    dropped = 0
    kept_middle: list[dict[str, Any]] = []
    running = sum(estimate_tokens(m) for m in head) + sum(estimate_tokens(m) for m in tail)

    for msg in reversed(middle):
        msg_tokens = estimate_tokens(msg)
        if running + msg_tokens < max_tokens:
            kept_middle.append(msg)
            running += msg_tokens
        else:
            dropped += 1

    kept_middle.reverse()

    compacted: list[dict[str, Any]] = list(head)
    if dropped > 0:
        compacted.append({
            "role": "system",
            "content": f"[Context compacted: {dropped} earlier turns omitted to stay within token budget.]",
        })
    compacted.extend(kept_middle)
    compacted.extend(tail)
    return compacted, dropped