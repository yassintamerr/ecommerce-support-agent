from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from src.agents.orchestrator import SupportOrchestrator
from src.config import get_settings
from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.llm.router import LLMRouter
from src.memory.retriever import HybridPolicyRetriever
from src.memory.user_memory import UserMemoryStore
from src.observability.telemetry import init_telemetry, render_prometheus_metrics
from src.tools.store_tools import StoreToolbox

settings = get_settings()
init_telemetry()
seed_database(settings.database_path)

repo = StoreRepository(settings.database_path)
retriever = HybridPolicyRetriever(repo, include_reviews=True)
memory_store = UserMemoryStore(settings.database_path)
toolbox = StoreToolbox(
    repo,
    timeout_seconds=settings.mcp_tool_timeout_seconds,
    max_retries=settings.mcp_tool_max_retries,
)
llm_router = LLMRouter(settings)
orchestrator = SupportOrchestrator(repo, retriever, toolbox, memory_store, llm_router, settings)

app = FastAPI(
    title="E-Commerce Order Support Agent",
    description="Multi-agent AI capstone with MCP tools, guardrails, HITL approvals, and observability.",
    version="0.7.0",
)

UI_INDEX_PATH = Path(__file__).resolve().parent.parent / "ui" / "index.html"


@app.get("/", include_in_schema=False)
def serve_ui() -> FileResponse:
    """Serve the lightweight HTML/JS chat and HITL supervisor UI."""
    return FileResponse(UI_INDEX_PATH)


class ChatRequest(BaseModel):
    user_id: str = Field(..., examples=["u_alice"])
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str | None = None
    autonomy_mode: Literal["assist", "copilot", "auto_safe"] = "copilot"
    orchestration_mode: Literal["multi", "single"] = "multi"
    prompt_version: Literal["v1", "v2"] | None = None
    provider: Literal["gemini", "groq", "mock"] | None = None


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    decided_by: str = "supervisor_1"
    decision_note: str = ""


class FaultInjectionRequest(BaseModel):
    tool_name: str | None = None
    mode: Literal["timeout", "transient_error", "hard_error"] = "timeout"
    remaining: int | None = None
    clear_all: bool = False


@app.get("/health")
def health() -> JSONResponse:
    """Liveness/readiness endpoint used by Docker Compose healthchecks."""
    return JSONResponse(
        {
            "status": "ok",
            "service": settings.otel_service_name,
            "env": settings.app_env,
            "prompt_version": settings.prompt_version,
            "llm": llm_router.status(),
            "policy_chunks": len(retriever.chunks),
            "quarantined_docs": len(retriever.quarantine_report()),
        }
    )


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    """Prometheus scrape endpoint."""
    return render_prometheus_metrics()


@app.get("/api/users")
def list_users() -> dict[str, Any]:
    users = repo.list_users()
    for user in users:
        user["orders"] = repo.list_orders_for_user(user["user_id"])
    return {"users": users}


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    return await orchestrator.handle_message(
        user_id=req.user_id,
        message=req.message,
        session_id=req.session_id,
        autonomy_mode=req.autonomy_mode,
        orchestration_mode=req.orchestration_mode,
        prompt_version=req.prompt_version,
        provider=req.provider,
    )


@app.get("/api/approvals")
def list_approvals(status: str | None = None) -> dict[str, Any]:
    return {"approvals": repo.list_approvals(status=status)}


@app.post("/api/approvals/{approval_id}/decide")
def decide_approval(approval_id: str, req: ApprovalDecisionRequest) -> dict[str, Any]:
    result = repo.apply_approved_action(
        approval_id,
        approved=req.approved,
        decided_by=req.decided_by,
        decision_note=req.decision_note,
    )
    if not result:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    return result


@app.get("/api/escalations")
def list_escalations() -> dict[str, Any]:
    return {"escalations": repo.list_escalations()}


@app.get("/api/audit")
def list_audit(limit: int = 50) -> dict[str, Any]:
    return {"audit_log": repo.list_audit_log(limit=limit)}


@app.get("/api/policies/quarantine")
def get_quarantine() -> dict[str, Any]:
    return {"quarantined": retriever.quarantine_report()}


@app.post("/api/demo/fault")
def configure_fault(req: FaultInjectionRequest) -> dict[str, Any]:
    """Controlled fault injection endpoint for demo check ('break a tool')."""
    if req.clear_all:
        toolbox.clear_faults()
        return {"status": "cleared", "active_faults": toolbox.injected_faults}
    if not req.tool_name:
        raise HTTPException(status_code=400, detail="tool_name is required unless clear_all=true")
    toolbox.inject_fault(req.tool_name, mode=req.mode, remaining=req.remaining)
    return {"status": "injected", "active_faults": toolbox.injected_faults}
