# E-Commerce Order Support Agent (Agentic AI Capstone)

A multi-agent e-commerce customer support system built with **FastAPI**, **LangGraph**, **MCP**, **OpenTelemetry + Grafana**, and dual free-tier LLM routing (**Gemini + Groq**).

## Quick Start (One Command)
1. Copy `.env.example` to `.env` and add your free-tier `GEMINI_API_KEY` and/or `GROQ_API_KEY`:
   ```bash
   cp .env.example .env
   ```
   *(On Windows PowerShell: `Copy-Item .env.example .env`)*
2. Start the stack:
   ```bash
   docker compose up --build
   ```
3. Verify health:
   ```bash
   curl http://localhost:8000/health
   ```

## Security Notice
Never commit `.env` or any real API keys to git. Only `.env.example` with placeholder values is tracked.

## Project Structure
- `docs/` — Use case & baseline (C1), ADRs (C2), MAESTRO threat model (C12)
- `src/api/` — FastAPI backend & health endpoint (UI added in M7)
- `src/config.py` — Typed environment configuration
- `Dockerfile`, `docker-compose.yml` — Containerized one-command setup
