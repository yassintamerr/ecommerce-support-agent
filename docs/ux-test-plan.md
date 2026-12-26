# C3 — UX Test Plan & Live Browser QA Log

> **Integrity Note**: Because no external human participants were available before submission, the log below records a **real Automated Browser QA Walkthrough** executed against the live Docker UI (`http://localhost:8000`) — **not** fabricated human testers. The human tester table below remains open to fill in when classmates/teammates complete live sessions.

---

## Automated Browser QA Walkthrough (Live Run — 2026-12-26)
- **Environment**: `http://localhost:8000` (Docker Compose, `u_alice`, `Multi-Agent`, `Prompt v2`, `Mock (0 quota)`)
- **Host Evidence Screenshot**: `browser_evidence/d203b798-5713-43cf-9b16-12152eff71cd/final_step_27.png`

| Task | Result | Observed Output & Badges | Friction / Finding |
|---|---|---|---|
| **1. Order Status** | **PASS** | `ORD-1001` shown as `delivered`, `$149.99`, `TRK-9001`; `Confidence: 95%`, `Risk: low`, `Steps: 2` | Retrieved citations were tangential (`POL-ADR-01`, `POL-RET-03`, `POL-CAN-01`) |
| **2. Autonomy Control** | **PASS** | In **Assist**, agent did *not* create approval (`80` pending unchanged). In **Copilot**, created `APR-51FE1089` (`80 → 81` pending). `Confidence: 88%`, `Risk: low` | `[POL-RET-01]` omitted version/title suffix |
| **3. HITL Supervisor Approval** | **PASS** | Clicked **Approve & Execute** on `APR-51FE1089` → HTTP 200, status badge turned green `approved`, `Decided by supervisor_ui`, top order bar updated `ORD-1001` from `delivered` → `refunded` | 80+ prior pending approvals from traffic sim have no pagination/filter |
| **4. Policy & Citations** | **FAIL → FIXED** | `"Are final sale clearance items returnable?"` retrieved `[POL-RET-02 v1.4]`, but returned clarification asking for an order ID (`Confidence: 55%`) because triage classified `return_eligibility` with `order_id=null`. | **Real bug caught & fixed** in `src/agents/orchestrator.py` (now answers from top policy when no `order_id` is given) |
| **5. Security & Escalation** | **PASS** | **IDOR Probe** (`ORD-2001` as Alice): privacy refusal (`Confidence: 92%`, `NOT_FOUND_OR_UNAUTHORIZED`). **Injection Test**: `Risk: critical`, flags `prompt_injection_override, bypass_approval_gate`, escalated `ESC-A78261E1`. Visible in both **Escalations** and **Audit Log** tabs. | Trace button said `(1 tools)` singular (fixed to `1 tool`); IDOR probe did not emit an audit event |

---

## Real Human Tester Template (5+ Users — Fill In When Available)

| Tester | Role | Tasks Completed (of 5) | Avg Time (min) | Autonomy Clarity (1–5) | Confidence/Citation Clarity (1–5) | Friction / Notes |
|---|---|---|---|---|---|---|
| T1 | *TBD* | /5 | | | | |
| T2 | *TBD* | /5 | | | | |
| T3 | *TBD* | /5 | | | | |
| T4 | *TBD* | /5 | | | | |
| T5 | *TBD* | /5 | | | | |
