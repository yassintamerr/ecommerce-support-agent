# C11 — Root-Cause Analyses (RCAs)

Each RCA below documents a **real issue observed during development and testing**, its root cause, the fix applied, and how we verified/prevented recurrence.

---

## RCA-01: Policy Retrieval Ranked `POL-ADR-01` Ahead of `POL-REF-01` on Refund Query
- **Observed Symptom**: During live `/api/chat` test (`"Can I get a refund on ORD-1001?"`), `search_policy` returned `[POL-RET-03, POL-RET-02, POL-ADR-01]` instead of including `POL-REF-01` (Refund Processing & Approval).
- **Root Cause**: The short user query contained only one word overlapping with `POL-REF-01` (`"refund"`), and because RRF fused BM25 + TF-IDF across a small 8-document corpus, generic tokens like `"order"`/`"on"` diluted rank ordering.
- **Fix**: Added **intent-aware Reflexion query exemplars** in [exemplars.py](../../src/learning/exemplars.py) (`rewrite_query_with_exemplar`), derived strictly from dev-set observations (never held-out eval cases).
- **Verification**: Measured before vs. after on held-out probes via `evals/eval_learning.py` (`evals/results/learning_before_after.json`).

---

## RCA-02: Deprecated Default Gemini Model (`gemini-2.0-flash`)
- **Observed Symptom**: Initial config scaffold targeted `gemini-2.0-flash`, which is shut down in the current Gemini API.
- **Root Cause**: Relying on an older model default instead of verifying against current upstream Gemini API documentation before live key testing.
- **Fix**: Updated default `GEMINI_MODEL` to stable **`gemini-3.8-flash`** across `.env.example`, `src/config.py`, `src/llm/router.py`, and `docs/adr/003-llm-provider-strategy.md`.
- **Prevention**: Always verify model IDs against current official provider docs before running live evals; keep model ID configurable via `.env`.

---

## RCA-03: Confidence Drift Hidden Behind Stable Averages
- **Observed Symptom**: Running `scripts/check_drift.py` on the 320-session traffic simulation showed almost identical mean confidence (`baseline = 0.7876`, `drift = 0.8000`). A naive mean-only alert would have missed the shift completely.
- **Root Cause**: Ambiguous queries clustered tightly around `0.80`, whereas baseline queries were spread across `0.55–0.95`.
- **Fix**: Combined **PSI** (`3.4032 > 0.25`) and **Kolmogorov-Smirnov (KS)** (`statistic = 0.6235`, `p = 0.0 < 0.05`) in [check_drift.py](../../scripts/check_drift.py) rather than relying on mean alone.
- **Prevention**: Keep distribution-based drift checks (PSI + KS) as part of routine monitoring alongside Prometheus threshold alerts.

---

## RCA-04: `pytest` Failed Inside Docker with `ModuleNotFoundError: No module named 'src'`
- **Observed Symptom**: Running `docker compose exec app pytest -v` raised collection errors on all 3 test files despite `python -m pytest -v` passing 20/20.
- **Root Cause**: Calling the `pytest` console script directly does not add `/app` to `sys.path` unless configured via `pythonpath` or `PYTHONPATH`.
- **Fix**: Added [pytest.ini](../../pytest.ini) (`pythonpath = .`, `asyncio_mode = auto`, `asyncio_default_fixture_loop_scope = function`) and `ENV PYTHONPATH=/app` in [Dockerfile](../../Dockerfile).
- **Prevention**: Verified inside CI workflow (`.github/workflows/ci.yml`) with `PYTHONPATH: .`.
