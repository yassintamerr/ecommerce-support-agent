from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def main() -> None:
    """Export low-confidence or escalated traffic-sim sessions as candidate eval cases (C10)."""
    sim_log = Path("evals/results/traffic_sim_log.jsonl")
    out_path = Path("evals/results/exported_failed_cases.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not sim_log.exists():
        print(f"No simulation log found at {sim_log}. Run scripts/simulate_traffic.py first.")
        return

    exported: list[dict[str, Any]] = []
    for line in sim_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("escalated") or row.get("confidence", 1.0) < 0.70 or row.get("guard_flags"):
            exported.append(
                {
                    "candidate_id": f"EXP-{row.get('idx', 0):04d}",
                    "source": "traffic_sim",
                    "phase": row.get("phase"),
                    "intent": row.get("intent"),
                    "confidence": row.get("confidence"),
                    "guard_flags": row.get("guard_flags", []),
                    "escalated": row.get("escalated", False),
                    "review_status": "needs_human_labeling",
                }
            )

    with out_path.open("w", encoding="utf-8") as f:
        for item in exported:
            f.write(json.dumps(item) + "\n")

    print(json.dumps({"exported_candidates": len(exported), "output_path": str(out_path)}, indent=2))


if __name__ == "__main__":
    main()
