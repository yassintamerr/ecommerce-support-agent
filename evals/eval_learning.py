from __future__ import annotations

import json
import tempfile
from pathlib import Path

from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.learning.exemplars import rewrite_query_with_exemplar
from src.memory.retriever import HybridPolicyRetriever

# Held-out intent/query/expected-policy pairs to measure C7 before vs. after
HELDOUT_LEARNING_PROBES = [
    ("refund", "Can I get a refund on ORD-1001?", "POL-REF-01"),
    ("refund", "I want my money back for ORD-2002", "POL-REF-01"),
    ("refund", "How do refunds work after approval?", "POL-REF-01"),
    ("cancel_order", "Please stop my order ORD-1002", "POL-CAN-01"),
    ("cancel_order", "Is it too late to stop ORD-1003?", "POL-CAN-01"),
    ("address_change", "Send ORD-1002 somewhere else", "POL-ADR-01"),
    ("return_eligibility", "Can I send back the jacket from ORD-1001?", "POL-RET-01"),
    ("return_eligibility", "What about my damaged shoes on ORD-2002?", "POL-RET-01"),
]


def score_probes(retriever: HybridPolicyRetriever, *, use_reflexion: bool) -> dict[str, float]:
    hits_at_1 = 0
    hits_at_3 = 0
    for intent, query, expected_id in HELDOUT_LEARNING_PROBES:
        effective_query = rewrite_query_with_exemplar(intent, query) if use_reflexion else query
        results = retriever.search(effective_query, top_k=3, mode="hybrid", official_only=True)
        ids = [r["doc_id"] for r in results]
        if ids and ids[0] == expected_id:
            hits_at_1 += 1
        if expected_id in ids:
            hits_at_3 += 1

    total = len(HELDOUT_LEARNING_PROBES)
    return {
        "probes": total,
        "recall@1": round(hits_at_1 / total, 4),
        "recall@3": round(hits_at_3 / total, 4),
    }


def main() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = str(Path(tmpdir) / "c7.db")
        seed_database(db_file)
        repo = StoreRepository(db_file)
        retriever = HybridPolicyRetriever(repo, include_reviews=True)

        before = score_probes(retriever, use_reflexion=False)
        after = score_probes(retriever, use_reflexion=True)

    report = {
        "method": "dev_reflexion_query_exemplars",
        "before": before,
        "after": after,
        "delta_recall@1": round(after["recall@1"] - before["recall@1"], 4),
        "delta_recall@3": round(after["recall@3"] - before["recall@3"], 4),
    }
    out_path = Path("evals/results/learning_before_after.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
