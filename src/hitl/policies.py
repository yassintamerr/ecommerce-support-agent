from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from src.security.guards import redact_pii

Severity = Literal["low", "medium", "high", "critical"]

# Explicit, auditable escalation thresholds (C13)
CONFIDENCE_ESCALATION_THRESHOLD = 0.60
HIGH_VALUE_REFUND_THRESHOLD_USD = 250.0


@dataclass
class EscalationDecision:
    should_escalate: bool
    severity: Severity
    reason: str
    trigger: str


def evaluate_escalation_thresholds(
    *,
    confidence: float,
    input_risk_level: str,
    intent: str,
    tool_error: str | None = None,
    requested_refund_amount: float | None = None,
) -> EscalationDecision:
    """Deterministic escalation rules with explicit thresholds (C13)."""
    if input_risk_level == "critical":
        return EscalationDecision(
            should_escalate=True,
            severity="critical",
            reason="Critical security risk detected (prompt injection or approval bypass attempt).",
            trigger="security_critical",
        )
    if input_risk_level == "high":
        return EscalationDecision(
            should_escalate=True,
            severity="high",
            reason="High security risk detected (social engineering or data exfiltration probe).",
            trigger="security_high",
        )
    if intent == "escalation":
        return EscalationDecision(
            should_escalate=True,
            severity="medium",
            reason="Customer explicitly requested human review or disputed a policy decision.",
            trigger="user_requested",
        )
    if tool_error and "NOT_FOUND_OR_UNAUTHORIZED" not in tool_error:
        return EscalationDecision(
            should_escalate=True,
            severity="medium",
            reason=f"Tool reliability failure prevented safe resolution: {tool_error}",
            trigger="tool_failure",
        )
    if confidence < CONFIDENCE_ESCALATION_THRESHOLD:
        return EscalationDecision(
            should_escalate=True,
            severity="medium",
            reason=f"Agent confidence ({confidence:.2f}) fell below threshold ({CONFIDENCE_ESCALATION_THRESHOLD:.2f}).",
            trigger="low_confidence",
        )
    if requested_refund_amount is not None and requested_refund_amount > HIGH_VALUE_REFUND_THRESHOLD_USD:
        return EscalationDecision(
            should_escalate=True,
            severity="high",
            reason=(
                f"Refund amount (${requested_refund_amount:.2f}) exceeds high-value threshold "
                f"(${HIGH_VALUE_REFUND_THRESHOLD_USD:.2f})."
            ),
            trigger="high_value_refund",
        )
    return EscalationDecision(
        should_escalate=False,
        severity="low",
        reason="Within automated/copilot safety thresholds.",
        trigger="none",
    )


def build_escalation_context(
    *,
    message: str,
    intent: str,
    confidence: float,
    guard_flags: list[str],
    citations: list[str],
    tool_calls: list[dict[str, Any]],
    trigger: str,
) -> dict[str, Any]:
    """Build a PII-redacted context packet so human specialists never start from scratch."""
    return {
        "trigger": trigger,
        "intent": intent,
        "confidence": round(confidence, 2),
        "guard_flags": guard_flags,
        "citations": citations,
        "tool_calls_count": len(tool_calls),
        "message_preview_redacted": redact_pii(message)[:240],
    }
