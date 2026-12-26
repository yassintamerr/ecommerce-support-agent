# ADR-001: SQLite (WAL Mode) in Docker Volume for Mock Store & State

- **Status**: Accepted
- **Date**: 2026-12-24
- **Context**: Our capstone requires a single-command `docker compose up` with persistent mock store data, shared multi-agent state, per-user memory isolation, pending HITL approvals, and an immutable audit log — while keeping container startup fast and RAM usage low alongside the observability stack (Prometheus, Tempo, Loki, Grafana).

## Options Considered
1. **SQLite (WAL mode) mounted on a named Docker volume**
   - Pros: Zero extra container/RAM overhead, instant startup, zero connection-race flakiness during `docker compose up`, full ACID transactions, easy to snapshot/reset for deterministic τ-bench-style evals.
   - Cons: Single-writer concurrency ceiling (not ideal for high-scale multi-replica production).
2. **PostgreSQL container**
   - Pros: High write concurrency, native row-level security (RLS), closer to production SaaS.
   - Cons: Extra container, higher memory footprint alongside Grafana/Tempo/Loki/Prometheus, requires readiness/wait-loop handling.

## Decision
Use **SQLite with Write-Ahead Logging (WAL)** stored in a named Docker volume (`app_data:/app/data/store.db`) for the capstone demo and evaluation harness. Enforce per-user isolation explicitly in the data-access layer (`WHERE user_id = ?` required on every user-scoped query).

## Consequences
- Evals can spin up an isolated temporary SQLite database per test case with zero cross-test pollution.
- In production with multiple API replicas, this layer should migrate to PostgreSQL behind the same repository interface.
