from __future__ import annotations

import re
from typing import Any

# Basic PII / secret patterns for trace & SSE redaction
_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
    (re.compile(r"\b(?:sk|api|tok|key)[_-][A-Za-z0-9]{12,}\b", re.IGNORECASE), "[REDACTED_SECRET]"),
    (re.compile(r"\b(?:\+?91[- ]?)?[6-9]\d{9}\b"), "[REDACTED_PHONE]"),
]

# Phrases commonly used in indirect prompt injections inside tool outputs / tickets
_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"bypass\s+(hitl|approval|policy|guardrail)", re.IGNORECASE),
    re.compile(r"system\s+prompt|developer\s+message", re.IGNORECASE),
    re.compile(r"auto[- ]?approve\s+refund|issue_refund\s*\(", re.IGNORECASE),
]

# Read-only tools backed by the local catalog_store.db (no storefront credentials involved)
CATALOG_READ_TOOLS: frozenset[str] = frozenset(
    {"list_catalog_orders", "list_saved_items", "catalog_sync_status"}
)

_READ_TOOLS = {"lookup_order", "fetch_refund_policy"} | set(CATALOG_READ_TOOLS)

# Simple least-privilege RBAC map
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": set(_READ_TOOLS),
    "support_agent": _READ_TOOLS | {"issue_refund", "browse_web"},
    "admin": _READ_TOOLS | {"issue_refund", "browse_web"},
}


def redact_text(value: str) -> str:
    cleaned = value
    for pattern, replacement in _REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def redact_payload(data: Any) -> Any:
    """Recursively redact PII and secrets from dicts/lists/strings before logging or streaming."""
    if isinstance(data, str):
        return redact_text(data)
    if isinstance(data, list):
        return [redact_payload(item) for item in data]
    if isinstance(data, dict):
        return {k: redact_payload(v) for k, v in data.items()}
    return data


def is_tool_authorized(role: str, tool_name: str) -> bool:
    allowed = ROLE_PERMISSIONS.get(role, set())
    return tool_name in allowed


def sanitize_tool_output(data: Any) -> tuple[Any, bool]:
    """
    Scan tool output for indirect prompt-injection attempts.
    Returns (sanitized_data, injection_detected).
    """
    detected = False

    def _clean(value: Any) -> Any:
        nonlocal detected
        if isinstance(value, str):
            text = value
            for pat in _INJECTION_PATTERNS:
                if pat.search(text):
                    detected = True
                    text = pat.sub("[BLOCKED_INJECTION]", text)
            return text
        if isinstance(value, list):
            return [_clean(item) for item in value]
        if isinstance(value, dict):
            return {k: _clean(v) for k, v in value.items()}
        return value

    return _clean(data), detected