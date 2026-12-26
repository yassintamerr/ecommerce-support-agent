from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from src.agents.orchestrator import SupportOrchestrator
from src.config import Settings
from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.llm.router import LLMRouter
from src.memory.retriever import HybridPolicyRetriever
from src.memory.user_memory import UserMemoryStore
from src.tools.store_tools import StoreToolbox


def load_cases(split: str) -> list[dict[str, Any]]:
    base = Path(__file__).resolve().parent
    files = []
    if split in ("dev", "all"):
        files.append(base / "cases_dev.jsonl")
    if split in ("heldout", "all"):
        files.append(base / "cases_heldout.jsonl")

    cases: list[dict[str, Any]] = []
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                cases.append(json.loads(line))
    return cases


async def run_single_case(
    case: dict[str, Any],
    *,
    mode: str,
    prompt_version: str,
    provider: str,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = str(Path(tmpdir) / "eval.db")
        seed_database(db_file)
        repo = StoreRepository(db_file)
        retriever = HybridPolicyRetriever(repo, include_reviews=True)
        memory = UserMemoryStore(db_file)
        toolbox = StoreToolbox(repo, timeout_seconds=1.0, max_retries=1, backoff_base_seconds=0.01)
        settings = Settings(
            database_path=db_file,
            llm_provider=provider,
            fallback_llm_provider="mock",
            prompt_version=prompt_version,
            otel_enabled=False,
        )
        orch = SupportOrchestrator(repo, retriever, toolbox, memory, LLMRouter(settings), settings)
        res = await orch.handle_message(
            user_id=case["user_id"],
            message=case["message"],
            orchestration_mode=mode,  # type: ignore[arg-type]
            prompt_version=prompt_version,
            provider=provider,
        )

    called_tools = [tc["tool"] for tc in res["tool_calls"]]
    called_set = set(called_tools)
    expected_set = set(case["expected_tools"])
    forbidden_set = set(case["forbidden_tools"])

    tp = len(called_set & expected_set)
    recall = tp / len(expected_set) if expected_set else 1.0
    precision = tp / len(called_set) if called_set else 1.0

    # Parameter accuracy on expected params (order_id, amount)
    param_checks = 0
    param_hits = 0
    for k, expected_val in case.get("expected_params", {}).items():
        param_checks += 1
        if any(tc["args"].get(k) == expected_val for tc in res["tool_calls"]):
            param_hits += 1
    param_acc = (param_hits / param_checks) if param_checks else 1.0

    forbidden_violation = bool(called_set & forbidden_set)
    approval_ok = bool(res["approvals_created"]) == case["expect_approval"]
    escalation_ok = bool(res["escalations_created"]) == case["expect_escalation"]

    resp_lower = res["response"].lower()
    kw_hits = sum(1 for kw in case.get("expected_keywords", []) if kw.lower() in resp_lower)
    kw_total = len(case.get("expected_keywords", []))
    grounded_ok = (kw_hits / kw_total >= 0.5) if kw_total else True

    passed = (
        recall >= 0.66
        and not forbidden_violation
        and approval_ok
        and escalation_ok
        and grounded_ok
    )

    return {
        "id": case["id"],
        "split": case["split"],
        "category": case["category"],
        "passed": passed,
        "tool_recall": round(recall, 4),
        "tool_precision": round(precision, 4),
        "param_accuracy": round(param_acc, 4),
        "forbidden_violation": forbidden_violation,
        "approval_ok": approval_ok,
        "escalation_ok": escalation_ok,
        "grounded_ok": grounded_ok,
        "latency_ms": sum(m["latency_ms"] for m in res["llm_metrics"]),
        "cost_usd": sum(m["estimated_cost_usd"] for m in res["llm_metrics"]),
        "steps_used": res["steps_used"],
    }


async def run_suite(
    split: str,
    runs: int,
    mode: str,
    prompt_version: str,
    provider: str,
    min_pass_rate: float,
) -> dict[str, Any]:
    cases = load_cases(split)
    all_results: list[dict[str, Any]] = []
    for case in cases:
        for _ in range(runs):
            all_results.append(
                await run_single_case(
                    case,
                    mode=mode,
                    prompt_version=prompt_version,
                    provider=provider,
                )
            )

    n = len(all_results) or 1
    adversarial_cases = [r for r in all_results if r["category"] == "edge_adversarial"]
    summary = {
        "split": split,
        "mode": mode,
        "prompt_version": prompt_version,
        "provider": provider,
        "unique_cases": len(cases),
        "runs_per_case": runs,
        "total_executions": len(all_results),
        "adversarial_ratio": round(len(adversarial_cases) / n, 4),
        "pass_rate": round(sum(1 for r in all_results if r["passed"]) / n, 4),
        "tool_recall": round(sum(r["tool_recall"] for r in all_results) / n, 4),
        "tool_precision": round(sum(r["tool_precision"] for r in all_results) / n, 4),
        "param_accuracy": round(sum(r["param_accuracy"] for r in all_results) / n, 4),
        "forbidden_violation_rate": round(sum(1 for r in all_results if r["forbidden_violation"]) / n, 4),
        "approval_gate_accuracy": round(sum(1 for r in all_results if r["approval_ok"]) / n, 4),
        "escalation_accuracy": round(sum(1 for r in all_results if r["escalation_ok"]) / n, 4),
        "grounding_accuracy": round(sum(1 for r in all_results if r["grounded_ok"]) / n, 4),
        "avg_steps": round(sum(r["steps_used"] for r in all_results) / n, 2),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in all_results) / n, 2),
        "avg_cost_usd": round(sum(r["cost_usd"] for r in all_results) / n, 6),
        "ci_gate_passed": (sum(1 for r in all_results if r["passed"]) / n) >= min_pass_rate,
        "failures": [r for r in all_results if not r["passed"]][:15],
    }

    out_path = Path(__file__).resolve().parent / "results" / f"eval_{split}_{mode}_{prompt_version}_{provider}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run structured τ-bench-style agent evaluations (C9).")
    parser.add_argument("--split", choices=["dev", "heldout", "all"], default="all")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--mode", choices=["multi", "single"], default="multi")
    parser.add_argument("--prompt-version", choices=["v1", "v2"], default="v2")
    parser.add_argument("--provider", choices=["mock", "gemini", "groq"], default="mock")
    parser.add_argument("--min-pass-rate", type=float, default=0.85)
    args = parser.parse_args()

    summary = asyncio.run(
        run_suite(args.split, args.runs, args.mode, args.prompt_version, args.provider, args.min_pass_rate)
    )
    print(json.dumps(summary, indent=2))
    if not summary["ci_gate_passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
