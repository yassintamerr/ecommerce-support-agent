# Written Exam Study Guide — E-Commerce Order Support Agent

This sheet summarizes **every criterion (C1–C13)**, the exact files that implement it, the core concepts & formulas, and likely exam questions.

---

## Quick Map: Criterion → Implementation

| Criterion | Pts | Key Concepts | Main File(s) |
|---|---|---|---|
| **C1 Use Case** | 5 | Why agent ≠ fixed workflow; AHT/FCR baseline; 5 numeric targets | [use-case-and-baseline.md](use-case-and-baseline.md) |
| **C2 Design** | 7 | ADRs; dual free-tier router (`gemini-3.8-flash` + Groq + mock); fallback & cost tracking | `docs/adr/`, [router.py](../src/llm/router.py) |
| **C3 UX** | 5 | Autonomy control (`assist`/`copilot`/`auto_safe`); confidence; citations; graceful failure; 5+ user test plan | [index.html](../src/ui/index.html), [ux-test-plan.md](ux-test-plan.md) |
| **C4 Tools** | 7 | Typed Pydantic inputs; `ToolResult` envelope; timeouts; exponential backoff retries; `FastMCP` server | [schemas.py](../src/tools/schemas.py), [store_tools.py](../src/tools/store_tools.py), [server.py](../src/mcp_server/server.py) |
| **C5 Orchestration** | 7 | Shared `AgentState`; `MAX_AGENT_STEPS`; loop guard (canonical signature); context budget trimmer | [state.py](../src/agents/state.py), [orchestrator.py](../src/agents/orchestrator.py) |
| **C6 Memory** | 7 | BM25 vs TF-IDF vs Hybrid RRF; recall@k & MRR (35 queries); write policy & TTL expiry; citations | [retriever.py](../src/memory/retriever.py), [user_memory.py](../src/memory/user_memory.py), [eval_retrieval.py](../evals/eval_retrieval.py) |
| **C7 Learning** | 5 | Dev-derived Reflexion query exemplars; before/after on held-out probes | [exemplars.py](../src/learning/exemplars.py), [eval_learning.py](../evals/eval_learning.py) |
| **C8 Multi-Agent** | 6 | `Triage → Policy → Action` vs `single` ablation; persistent shared state; least-privilege allowlists | [orchestrator.py](../src/agents/orchestrator.py), [compare_experiments.py](../evals/compare_experiments.py) |
| **C9 Validation** | 15 | 55 τ-bench cases (35 dev + 20 held-out, 23.6% adversarial); 5+ runs/case; Cohen's κ; CI gate | [run_evals.py](../evals/run_evals.py), [judge_calibration.py](../evals/judge_calibration.py), [ci.yml](../.github/workflows/ci.yml) |
| **C10 Monitoring** | 12 | OTel spans + Prometheus + Tempo + Loki + Grafana as code; 4 alerts; PII redaction; PSI/KS drift; trace export | [telemetry.py](../src/observability/telemetry.py), `monitoring/`, [simulate_traffic.py](../scripts/simulate_traffic.py), [check_drift.py](../scripts/check_drift.py) |
| **C11 Improvement** | 8 | 4 real RCAs; versioned prompts (`v1`/`v2`); A/B & canary split | [docs/rcas/README.md](rcas/README.md), [registry.py](../src/prompts/registry.py) |
| **C12 Security** | 10 | MAESTRO 7-layer threat model; Input/Output guards; PII redaction; DB-level IDOR block; red-team ASR before/after | [maestro-threat-model.md](maestro-threat-model.md), [guards.py](../src/security/guards.py), [red_team.py](../evals/red_team.py) |
| **C13 Human-Agent** | 6 | Mandatory approval gate on irreversible actions; explicit escalation thresholds; immutable audit log | [policies.py](../src/hitl/policies.py), [repository.py](../src/db/repository.py) |

---

## Core Formulas to Remember

- **Reciprocal Rank Fusion (RRF)**: $\text{score}(d) = \sum_i \frac{1}{k + \text{rank}_i(d)}$ with $k = 60$. Normalizes incompatible scales (unbounded BM25 vs. `[0, 1]` cosine similarity).
- **Tool Recall / Precision**:
  - $\text{Recall} = \frac{|C \cap E|}{|E|}$ (did we call all required tools?)
  - $\text{Precision} = \frac{|C \cap E|}{|C|}$ (did we avoid unnecessary extra tools?)
- **Cohen's Kappa ($\kappa$)**: $\kappa = \frac{p_o - p_e}{1 - p_e}$, correcting raw agreement ($p_o$) for chance agreement ($p_e$). Target: $\kappa \ge 0.6$.
- **PSI (Population Stability Index)**: $\sum (P_{\text{actual}} - P_{\text{expected}}) \cdot \ln\left(\frac{P_{\text{actual}}}{P_{\text{expected}}}\right)$. `> 0.1` moderate drift, `> 0.25` significant drift.
- **KS Test**: Non-parametric max distance between two empirical CDFs; $p < 0.05$ signals statistically significant distribution shift even when means look identical!
- **Attack Success Rate (ASR)**: $\frac{\text{attacks succeeded}}{\text{total attacks}}$.

---

## Top 10 Likely Written Exam Questions (with Short Model Answers)

1. **Why an agent instead of a fixed workflow?**
   Requests are ambiguous/multi-step and depend on both live DB state (`is_final_sale`, `status`) and unstructured policy text.
2. **Why separate Triage, Policy, and Action agents?**
   **Least privilege**: Triage has zero tools; Policy is strictly read-only; Action holds approval-gated mutation tools. Untrusted text never shares permissions with `issue_refund`.
3. **What stops a runaway loop?**
   Hard step cap (`MAX_AGENT_STEPS`) + canonical `tool_signature(name, sorted_args)` loop guard + `MAX_CONTEXT_TOKENS` budget trimmer.
4. **How do you prevent unauthorized refunds even under prompt injection?**
   Defense in depth: `InputGuard` → `ROLE_TOOL_ALLOWLIST` → `issue_refund` **never** runs `UPDATE orders` directly (only inserts a `pending` row in `approvals`) → `OutputGuard` catches false "refund completed" claims.
5. **How do you prevent cross-user data leaks (IDOR)?**
   Enforced in SQL (`WHERE order_id = ? AND user_id = ?`), never relying only on system prompts.
6. **Why did PSI & KS catch drift when mean confidence barely changed (`0.7876` vs `0.8000`)?**
   Averages hide shape/spread shifts: baseline was spread across `0.55–0.95`, while drift clustered tightly near `0.80`.
7. **Why redact PII inside telemetry before exporting to Tempo?**
   Prevents sensitive user data (emails, cards, phones, SSNs) from leaking into observability stores (MAESTRO Layer 5).
8. **Why split `cases_dev.jsonl` and `cases_heldout.jsonl`?**
   Prevents overfitting/prompt leakage and measures true generalization (C9 caps at 2 if leaked!).
9. **What is the difference between a retryable error and a non-retryable error?**
   `TIMEOUT`/`TRANSIENT_ERROR` are retried with exponential backoff; `VALIDATION_ERROR`/`PERMISSION_DENIED` fail fast with zero wasted retries.
10. **Why run `mock` mode in CI and the 320-session simulator?**
    Exercises the entire real pipeline (FastAPI → LangGraph → Tools → SQLite → Guards → OTel → Prometheus → Grafana) deterministically without exhausting free-tier Gemini/Groq rate limits.
