from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from scipy.stats import ks_2samp


def compute_psi(expected: np.ndarray, actual: np.ndarray, bins: int = 10) -> float:
    """Population Stability Index (PSI). >0.1 moderate drift, >0.25 significant drift."""
    edges = np.linspace(min(expected.min(), actual.min()), max(expected.max(), actual.max()), bins + 1)
    if edges[0] == edges[-1]:
        return 0.0
    exp_hist, _ = np.histogram(expected, bins=edges)
    act_hist, _ = np.histogram(actual, bins=edges)
    exp_pct = np.clip(exp_hist / max(len(expected), 1), 1e-4, 1.0)
    act_pct = np.clip(act_hist / max(len(actual), 1), 1e-4, 1.0)
    return float(np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct)))


def main() -> None:
    log_path = Path("evals/results/traffic_sim_log.jsonl")
    if not log_path.exists():
        raise FileNotFoundError(f"{log_path} not found. Run scripts/simulate_traffic.py first.")

    rows: list[dict[str, Any]] = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    baseline = [r for r in rows if r["phase"] == "baseline"]
    recent = [r for r in rows if r["phase"] == "drift"] or rows[int(len(rows) * 0.75) :]

    base_conf = np.array([r["confidence"] for r in baseline], dtype=float)
    drift_conf = np.array([r["confidence"] for r in recent], dtype=float)

    psi_conf = compute_psi(base_conf, drift_conf)
    ks_stat, ks_p = ks_2samp(base_conf, drift_conf)

    report = {
        "baseline_samples": len(base_conf),
        "drift_samples": len(drift_conf),
        "baseline_mean_confidence": round(float(base_conf.mean()), 4),
        "drift_mean_confidence": round(float(drift_conf.mean()), 4),
        "confidence_psi": round(psi_conf, 4),
        "confidence_ks_statistic": round(float(ks_stat), 4),
        "confidence_ks_p_value": round(float(ks_p), 6),
        "drift_detected": bool(psi_conf > 0.25 or ks_p < 0.05),
    }

    out_path = Path("evals/results/drift_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
