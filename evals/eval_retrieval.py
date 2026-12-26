from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.memory.retriever import HybridPolicyRetriever, RetrievalMode


def load_queries(path: Path) -> list[dict[str, Any]]:
    queries = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                queries.append(json.loads(line))
    return queries


def evaluate_mode(
    retriever: HybridPolicyRetriever,
    queries: list[dict[str, Any]],
    mode: RetrievalMode,
) -> dict[str, float]:
    hits = {1: 0, 3: 0, 5: 0}
    mrr_sum = 0.0

    for item in queries:
        expected = set(item["expected_ids"])
        results = retriever.search(item["query"], top_k=5, mode=mode, official_only=True)
        retrieved_ids = [r["doc_id"] for r in results]

        for k in (1, 3, 5):
            if expected.intersection(retrieved_ids[:k]):
                hits[k] += 1

        rr = 0.0
        for idx, doc_id in enumerate(retrieved_ids, start=1):
            if doc_id in expected:
                rr = 1.0 / idx
                break
        mrr_sum += rr

    total = len(queries) or 1
    return {
        "queries": total,
        "recall@1": round(hits[1] / total, 4),
        "recall@3": round(hits[3] / total, 4),
        "recall@5": round(hits[5] / total, 4),
        "mrr": round(mrr_sum / total, 4),
    }


def main() -> None:
    queries_path = Path(__file__).resolve().parent / "retrieval_queries.jsonl"
    queries = load_queries(queries_path)

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "eval_rag.db")
        seed_database(db_path)
        repo = StoreRepository(db_path)
        retriever = HybridPolicyRetriever(repo, include_reviews=True)

        report: dict[str, Any] = {
            "num_queries": len(queries),
            "num_indexed_chunks": len(retriever.chunks),
            "num_quarantined_chunks": len(retriever.quarantine_report()),
            "results": {},
        }
        for mode in ("bm25", "tfidf", "hybrid"):
            report["results"][mode] = evaluate_mode(retriever, queries, mode)

        out_path = Path(__file__).resolve().parent / "results" / "retrieval_benchmark.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
