from __future__ import annotations

import json
from typing import Any, Literal, TypedDict

from src.llm.router import estimate_tokens

AutonomyMode = Literal["assist", "copilot", "auto_safe"]
OrchestrationMode = Literal["multi", "single"]


class AgentState(TypedDict, total=False):
    """Persistent shared state passed across Triage, Policy/Retrieval, and Action nodes."""

    # Request context
    user_id: str
    session_id: str
    message: str
    autonomy_mode: AutonomyMode
    orchestration_mode: OrchestrationMode
    prompt_version: str
    provider: str | None

    # Extracted slots (Triage Agent)
    intent: str
    order_id: str | None
    requested_amount: float | None
    new_address: str | None
    suspicious_flag: bool

    # Evidence gathered (Policy/Retrieval Agent)
    user_memory: list[dict[str, Any]]
    order_data: dict[str, Any] | None
    eligibility_data: dict[str, Any] | None
    retrieved_policies: list[dict[str, Any]]
    citations: list[str]

    # Action outputs (Action Agent)
    approvals_created: list[dict[str, Any]]
    escalations_created: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    confidence: float
    final_response: str
    error_summary: str | None

    # Guardrails (C5, C12)
    step_count: int
    max_steps: int
    seen_tool_signatures: list[str]
    context_tokens_used: int
    max_context_tokens: int
    input_risk_level: str
    guard_flags: list[str]
    llm_metrics: list[dict[str, Any]]
    trace: list[dict[str, Any]]


def tool_signature(tool_name: str, args: dict[str, Any]) -> str:
    """Canonical signature used by the loop guard to detect duplicate tool calls."""
    return f"{tool_name}:{json.dumps(args, sort_keys=True)}"


def can_execute_step(state: AgentState) -> tuple[bool, str | None]:
    """Enforce hard step limit (C5)."""
    step_count = state.get("step_count", 0)
    max_steps = state.get("max_steps", 8)
    if step_count >= max_steps:
        return False, f"Step limit reached ({step_count}/{max_steps}). Escalating to prevent runaway loop."
    return True, None


def trim_context_budget(items: list[str], max_tokens: int) -> tuple[list[str], int]:
    """Keep context strictly within `max_tokens` budget by keeping highest-priority items."""
    kept: list[str] = []
    used = 0
    for item in items:
        cost = estimate_tokens(item)
        if used + cost > max_tokens:
            break
        kept.append(item)
        used += cost
    return kept, used
