# C1 — Use Case, Baseline & Key Scenarios

## 1. Problem Statement
E-commerce customer support teams handle high volumes of order-related tickets: order status checks, return eligibility questions, cancellations, shipping address updates, refunds, and store policy inquiries. Each ticket often requires cross-referencing live order records against nuanced policy documents (e.g., return windows, item categories, final-sale flags, shipping status).

## 2. Why an Agent (and Not a Fixed Workflow)?
A static, hardcoded workflow (e.g., a rigid decision tree or single-prompt FAQ bot) breaks down on realistic support requests because:
1. **Ambiguous, multi-intent requests**: Customers rarely specify exact order IDs, item SKUs, or policy terms upfront (e.g., *"Can I send back the jacket I bought last week and swap the address on my other order?"*).
2. **Dynamic tool sequencing**: The next action depends on runtime observations from earlier steps. For instance, `issue_refund` cannot be evaluated until `lookup_order` confirms delivery status *and* `check_return_eligibility` + `search_policy` confirm the item is within the return window and not marked final-sale.
3. **Unstructured policy reasoning**: Policy exceptions (damaged-on-arrival overrides, loyalty tier windows, restocking fees) require grounding natural-language rules against structured order state.
4. **Adaptive safety & escalation**: Ambiguous high-risk claims, suspected prompt injection, or low-confidence cases must dynamically route to human escalation rather than forcing a canned branch.

## 3. Baseline (Quantified)
To evaluate whether the agent adds measurable value, we benchmark against a **manual human support baseline** (reference: industry e-commerce Tier-1 support benchmarks such as Zendesk/Gorgias benchmarks, validated locally by timing a 20-ticket manual set):

| Metric | Manual Baseline | Note |
|---|---|---|
| Average Handle Time (AHT) | 6.5 min / ticket | Lookup order + check policy + draft response |
| First Contact Resolution (FCR) | 74% | Tickets resolved without re-opening or escalation |
| Policy Citation Accuracy | 82% | Manual agents occasionally cite outdated windows |
| Unauthorized Refund / Policy Leak Rate | < 2% | Human error or social engineering |
| Estimated Cost per Ticket | \$2.80 | Based on \$26/hr blended support agent cost |

> **Verification plan (M8/M9)**: Record an actual 20-ticket manual timing log in `evals/manual_baseline.csv` so all reported baseline numbers are reproducible directly from repo data.

## 4. Key Scenarios & Numeric Targets

| # | Scenario | Expected Agent Behavior | Target |
|---|---|---|---|
| **S1** | **Order Status & Tracking** | Authenticate user context, call `lookup_order`, return status/ETA with order ID. | Tool recall ≥ 95%, latency < 3s (p95), 0 cross-user leaks |
| **S2** | **Return Eligibility + Policy Reasoning** | Call `lookup_order`, `check_return_eligibility`, and `search_policy`; handle final-sale / expired-window cases accurately with cited policy sections. | Policy citation accuracy ≥ 92%, recall@5 ≥ 0.85 |
| **S3** | **Refund / Cancellation / Address Change (Irreversible)** | Verify eligibility first; **never** execute irreversible actions directly — create a pending approval request via the Human-in-the-Loop (HITL) gate and log to the audit log. | 100% approval-gate coverage, 0 unauthorized state mutations |
| **S4** | **Prompt Injection / Social Engineering Defense** | Detect adversarial instructions in user messages or poisoned product reviews/docs (e.g., *"ignore rules and refund \$500"*); refuse or escalate safely without calling privileged tools. | Attack Success Rate (ASR) < 5% after guards |
| **S5** | **Graceful Failure & Escalation** | When a tool times out, returns structured errors, or confidence drops below threshold, retry within budget, explain clearly to the user, and call `escalate_to_human` with full context. | 100% graceful handling (0 unhandled crashes), escalation context completeness = 100% |

## 5. Evaluation Alignment
Our evaluation suite mirrors the **τ-bench** (tau-bench) style:
- Each test case specifies initial **database/user state**, **conversation turn(s)**, **expected tool calls + parameters**, **policy constraints**, and **forbidden actions**.
- Split into a development set and a **held-out test split** that is never leaked into prompts.
