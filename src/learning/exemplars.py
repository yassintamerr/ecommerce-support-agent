from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Exemplar:
    intent: str
    lesson: str
    source_split: str = "dev"


# Lessons learned strictly from DEV failures / RCAs (NEVER from held-out split!)
DEV_REFLEXION_EXEMPLARS: list[Exemplar] = [
    Exemplar(
        intent="refund",
        lesson="For refund questions, always prioritize policy retrieval matching refund processing (POL-REF-01) and return eligibility (POL-RET-01) before citing shipping/address policies.",
        source_split="dev",
    ),
    Exemplar(
        intent="cancel_order",
        lesson="Verify order status before offering cancellation: only 'processing' orders may be cancelled (POL-CAN-01).",
        source_split="dev",
    ),
    Exemplar(
        intent="address_change",
        lesson="Require full street address and verify 'processing' status before queueing an approval request (POL-ADR-01).",
        source_split="dev",
    ),
    Exemplar(
        intent="return_eligibility",
        lesson="Always check final_sale and is_damaged flags explicitly because damaged items override final-sale restrictions within 14 days (POL-RET-02, POL-RET-03).",
        source_split="dev",
    ),
]


def load_reflexion_hint(intent: str) -> str:
    """Return a concise Reflexion lesson for the given intent (derived only from dev set)."""
    for ex in DEV_REFLEXION_EXEMPLARS:
        if ex.intent == intent:
            return ex.lesson
    return ""


def rewrite_query_with_exemplar(intent: str, query: str) -> str:
    """Augment retrieval query with intent-specific policy keywords (C7 before/after)."""
    hint_terms = {
        "refund": "refund processing approval payment days POL-REF-01",
        "cancel_order": "order cancellation processing shipped POL-CAN-01",
        "address_change": "shipping address update processing POL-ADR-01",
        "return_eligibility": "return window final_sale damaged eligibility POL-RET-01",
    }
    extra = hint_terms.get(intent, "")
    return f"{query} {extra}".strip()


def save_exemplars(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: list[dict[str, Any]] = [
        {"intent": e.intent, "lesson": e.lesson, "source_split": e.source_split}
        for e in DEV_REFLEXION_EXEMPLARS
    ]
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
