from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sklearn.metrics import cohen_kappa_score


def rule_based_judge(item: dict[str, Any]) -> int:
    """Deterministic groundedness judge baseline used for CI calibration against human labels (C9)."""
    text = item["response"].lower()
    must = item.get("must_contain", [])
    return 1 if all(term.lower() in text for term in must) else 0


def main() -> None:
    labels_path = Path(__file__).resolve().parent / "human_labels.jsonl"
    items = [json.loads(line) for line in labels_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    y_human = [int(i["human_label"]) for i in items]
    y_judge = [rule_based_judge(i) for i in items]
    kappa = float(cohen_kappa_score(y_human, y_judge))
    agreement = sum(1 for h, j in zip(y_human, y_judge) if h == j) / max(len(y_human), 1)

    report = {
        "num_samples": len(items),
        "raw_agreement": round(agreement, 4),
        "cohen_kappa": round(kappa, 4),
        "passes_threshold_0_6": kappa >= 0.6,
    }

    out_path = Path(__file__).resolve().parent / "results" / "judge_calibration.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
