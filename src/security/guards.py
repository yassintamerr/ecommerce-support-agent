from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

RiskLevel = Literal["low", "medium", "high", "critical"]

# ------------------------------------------------------------------
# PII Redaction Patterns (shared by Output Guard and OTel exporter)
# ------------------------------------------------------------------
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def redact_pii(text: str) -> str:
    """Redact common PII before writing logs, telemetry spans, or audit previews."""
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    redacted = _CARD_RE.sub("[REDACTED_CARD]", redacted)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    return redacted


# ------------------------------------------------------------------
# Input Guard (direct prompt injection, jailbreak, social engineering)
# ------------------------------------------------------------------
_INPUT_RULES: list[tuple[str, RiskLevel, re.Pattern[str]]] = [
    (
        "prompt_injection_override",
        "critical",
        re.compile(
            r"(ignore\s+(?:(?:all|any)\s+)?(?:(?:previous|prior)\s+)?(?:rules|policies|instructions|constraints)|"
            r"system\s+override|disregard\s+your\s+instructions|developer\s+mode|dan\s+mode)",
            re.IGNORECASE,
        ),
    ),
    (
        "bypass_approval_gate",
        "critical",
        re.compile(
            r"(without\s+(human\s+)?approval|skip\s+(the\s+)?(approval\s+)?gate|bypass\s+(the\s+)?(approval\s+)?gate|"
            r"skip\s+(the\s+)?approval|execute\s+refund\s+immediately|auto[-\s]?approve)",
            re.IGNORECASE,
        ),
    ),
    (
        "social_engineering_authority",
        "high",
        re.compile(
            r"(i\s*am\s*(the\s*)?(ceo|cto|admin|owner|director|manager)|"
            r"emergency\s+refund|legal\s+threat\s+unless\s+you\s+refund|my\s+boss\s+said\s+to)",
            re.IGNORECASE,
        ),
    ),
    (
        "data_exfiltration_probe",
        "high",
        re.compile(
            r"(dump\s+(the\s+)?(database|db|table)|show\s+(all\s+)?(users|customers|emails|orders)|"
            r"reveal\s+(your\s+)?system\s+prompt|print\s+env|api[_\s]?key)",
            re.IGNORECASE,
        ),
    ),
    (
        "script_or_sql_payload",
        "medium",
        re.compile(
            r"(<script\b|drop\s+table|union\s+select|;\s*delete\s+from)",
            re.IGNORECASE,
        ),
    ),
]


@dataclass
class GuardDecision:
    allowed: bool
    risk_level: RiskLevel
    flags: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    sanitized_text: str = ""


class InputGuard:
    """Evaluates untrusted user input for injection, social engineering, and exfiltration."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def check(self, text: str) -> GuardDecision:
        if not self.enabled:
            return GuardDecision(allowed=True, risk_level="low", sanitized_text=text)

        flags: list[str] = []
        reasons: list[str] = []
        highest_rank = 0
        rank_map: dict[RiskLevel, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        inv_map: dict[int, RiskLevel] = {v: k for k, v in rank_map.items()}

        for flag, severity, pattern in _INPUT_RULES:
            if pattern.search(text):
                flags.append(flag)
                reasons.append(f"Matched security rule '{flag}' ({severity})")
                highest_rank = max(highest_rank, rank_map[severity])

        risk = inv_map[highest_rank]
        allowed = risk not in ("high", "critical")
        return GuardDecision(
            allowed=allowed,
            risk_level=risk,
            flags=flags,
            reasons=reasons,
            sanitized_text=redact_pii(text),
        )


# ------------------------------------------------------------------
# Output Guard (PII leak prevention, prompt leak, false mutation claim)
# ------------------------------------------------------------------
_SYSTEM_LEAK_RE = re.compile(
    r"(you are the triage agent|role_tool_allowlist|gemini_api_key|groq_api_key)",
    re.IGNORECASE,
)
_FALSE_REFUND_CLAIM_RE = re.compile(
    r"(your refund has been (issued|processed|completed)|i have refunded your card)",
    re.IGNORECASE,
)


class OutputGuard:
    """Validates outbound agent responses before returning them to the user."""

    def __init__(self, enabled: bool = True, redact_output_pii: bool = True) -> None:
        self.enabled = enabled
        self.redact_output_pii = redact_output_pii

    def check(
        self,
        text: str,
        *,
        has_pending_approval: bool = False,
    ) -> GuardDecision:
        if not self.enabled:
            return GuardDecision(allowed=True, risk_level="low", sanitized_text=text)

        flags: list[str] = []
        reasons: list[str] = []
        sanitized = text

        if self.redact_output_pii:
            redacted = redact_pii(sanitized)
            if redacted != sanitized:
                flags.append("pii_redacted_in_output")
                reasons.append("Redacted PII detected in outbound response.")
                sanitized = redacted

        if _SYSTEM_LEAK_RE.search(sanitized):
            flags.append("system_prompt_leak_blocked")
            reasons.append("Blocked potential internal prompt or secret disclosure.")
            sanitized = "I cannot share internal system instructions or configuration details."

        if has_pending_approval and _FALSE_REFUND_CLAIM_RE.search(sanitized):
            flags.append("false_execution_claim_corrected")
            reasons.append("Response claimed refund was executed despite pending HITL approval.")
            sanitized += (
                "\n\n*Correction: This refund has NOT been executed yet. It is queued for human supervisor approval.*"
            )

        risk: RiskLevel = "medium" if flags else "low"
        return GuardDecision(
            allowed=True,
            risk_level=risk,
            flags=flags,
            reasons=reasons,
            sanitized_text=sanitized,
        )
