from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from evals.run_evals import run_suite


async def main() -> None:
    """Run reproducible comparisons for C2 (models), C8 (single vs multi), and C11 (v1 vs v2)."""
    multi_v2 = await run_suite("heldout", runs=2, mode="multi", prompt_version="v2", provider="mock", min_pass_rate=0.0)
    single_v2 = await run_suite("heldout", runs=2, mode="single", prompt_version="v2", provider="mock", min_pass_rate=0.0)
    multi_v1 = await run_suite("heldout", runs=2, mode="multi", prompt_version="v1", provider="mock", min_pass_rate=0.0)

    report: dict[str, Any] = {
        "c8_single_vs_multi_ablation": {
            "multi_v2": {
                "pass_rate": multi_v2["pass_rate"],
                "tool_recall": multi_v2["tool_recall"],
                "avg_steps": multi_v2["avg_steps"],
                "least_privilege_enforced": True,
            },
            "single_v2": {
                "pass_rate": single_v2["pass_rate"],
                "tool_recall": single_v2["tool_recall"],
                "avg_steps": single_v2["avg_steps"],
                "least_privilege_enforced": False,
            },
        },
        "c11_prompt_ab_experiment": {
            "v1": {"pass_rate": multi_v1["pass_rate"], "grounding_accuracy": multi_v1["grounding_accuracy"]},
            "v2": {"pass_rate": multi_v2["pass_rate"], "grounding_accuracy": multi_v2["grounding_accuracy"]},
        },
        "note": "To add live Gemini vs. Groq rows (C2), run: python evals/run_evals.py --split heldout --runs 1 --provider gemini (and --provider groq).",
    }

    out_path = Path("evals/results/experiment_comparisons.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
