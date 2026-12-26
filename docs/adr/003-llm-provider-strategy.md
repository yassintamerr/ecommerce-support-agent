# ADR-003: Dual Free-Tier LLM Router (Gemini + Groq) with Deterministic Replay Mode

- **Status**: Accepted
- **Date**: 2026-12-24
- **Context**: The project has free-tier API keys for **Google Gemini** and **Groq**. Free tiers have strict requests-per-minute (RPM) and tokens-per-minute (TPM) limits. At the same time, rubric C2 requires comparing 2+ models on our own evals (quality, latency, cost per task), and the must-have traffic simulator runs 300+ sessions.

## Decision
Build a unified `LLMRouter` interface supporting three modes:
1. **`gemini`** (`gemini-3.8-flash` or configurable): Primary provider with sliding-window RPM throttle, timeout, exponential backoff, and token usage accounting.
2. **`groq`** (`llama-3.1-8b-instant` or configurable): Fast low-latency secondary provider and automatic fallback on `429`/timeout errors from Gemini.
3. **`mock` / deterministic mode**: Rule-based/recorded execution used exclusively for **CI regression checks** and **high-volume 300+ session traffic simulation** so we never burn free-tier API quota on load testing or unit tests.

## Consequences
- Side-by-side evals on identical τ-bench cases directly measure quality, p50/p95 latency, token usage, and estimated cost per task for Gemini vs. Groq (C2).
- Demo and live interactive chats seamlessly fall back between Gemini and Groq if either free tier hits a rate limit.
- All reported eval numbers clearly tag the `provider`, `model`, and `mode` (`live` vs `mock`) so results are honest and reproducible.
