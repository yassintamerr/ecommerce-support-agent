# ADR-002: Three-Agent LangGraph Orchestration (Triage, Policy/Retrieval, Action)

- **Status**: Accepted
- **Date**: 2026-12-24
- **Context**: We need reliable, auditable multi-agent orchestration with persistent shared state, explicit step limits, loop guards, least-privilege tool access, and human-in-the-loop interrupts on irreversible actions (C5, C8, C12, C13).

## Options Considered
1. **Single monolithic agent with all tools**
   - Pros: Lowest latency (fewer LLM calls), simpler prompt.
   - Cons: Broader attack surface (one prompt sees untrusted reviews AND has access to `issue_refund`), harder to debug/trace per role, larger context budget.
2. **Three-agent supervised graph (`Triage → Policy/Retrieval → Action`)**
   - Pros: Clear separation of concerns and **least-privilege tool scoping** (`Triage`: no mutating tools; `Policy/Retrieval`: read-only search/lookup; `Action`: approval-gated mutations + escalation). Easy to instrument per-node OpenTelemetry spans and attach deterministic loop/step guards.
   - Cons: Slightly more LLM calls and latency per turn.

## Decision
Implement a **LangGraph state machine** with three specialized nodes:
- **Triage Agent**: Classifies intent, extracts order IDs/slots, assesses risk & autonomy mode, routes to Policy, Action, or Escalation.
- **Policy/Retrieval Agent**: Read-only agent that queries `lookup_order`, `check_return_eligibility`, and `search_policy` (with citations). Never has access to mutating tools.
- **Action Agent**: Validates preconditions and either answers read-only queries, creates a **HITL pending approval** for irreversible actions (`issue_refund`, `cancel_order`, `update_shipping_address`), or calls `escalate_to_human`.

We will also keep a **single-agent baseline** for a reproducible single-vs-multi ablation study (C8).

## Consequences
- Every transition is explicit, bounded by `MAX_AGENT_STEPS`, and logged to a persistent shared state object.
- Untrusted text retrieved from product reviews/policies never shares tool-calling privileges with `issue_refund`.
