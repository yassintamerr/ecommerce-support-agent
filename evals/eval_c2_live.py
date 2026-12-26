from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from evals.run_evals import load_cases, run_single_case

# Representative 5-case held-out subset to stay comfortably under free-tier RPM caps
SUBSET_IDS = {"TH-01", "TH-04", "TH-07", "TH-13", "TH-17"}


async def run_provider(provider: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for case in cases:
        row = await run_single_case(
            case,
            mode="multi",
            prompt_version="v2",
            provider=provider,
        )
        rows.append(row)
        await asyncio.sleep(1.5)  # gentle pacing for free-tier RPM

    n = len(rows) or 1
    return {
        "provider": provider,
        "cases": n,
        "pass_rate": round(sum(1 for r in rows if r["passed"]) / n, 4),
        "tool_recall": round(sum(r["tool_recall"] for r in rows) / n, 4),
        "param_accuracy": round(sum(r["param_accuracy"] for r in rows) / n, 4),
        "grounding_accuracy": round(sum(r["grounded_ok"] for r in rows) / n, 4),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in rows) / n, 2),
        "avg_cost_usd": round(sum(r["cost_usd"] for r in rows) / n, 6),
        "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
    }


async def main() -> None:
    heldout = [c for c in load_cases("heldout") if c["id"] in SUBSET_IDS]
    gemini_summary = await run_provider("gemini", heldout)
    groq_summary = await run_provider("groq", heldout)

    report = {
        "subset_ids": sorted(SUBSET_IDS),
        "results": {
            "gemini": gemini_summary,
            "groq": groq_summary,
        },
    }
    out_path = Path("evals/results/c2_live_model_comparison.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
