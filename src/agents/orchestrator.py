from __future__ import annotations

import re
import time
import uuid
from typing import Any

from langgraph.graph import END, StateGraph

from src.agents.state import (
    AgentState,
    AutonomyMode,
    OrchestrationMode,
    can_execute_step,
    tool_signature,
    trim_context_budget,
)
from src.config import Settings, get_settings
from src.db.repository import StoreRepository
from src.hitl.policies import build_escalation_context, evaluate_escalation_thresholds
from src.llm.router import LLMRouter
from src.memory.retriever import HybridPolicyRetriever
from src.memory.user_memory import UserMemoryStore
from src.observability.telemetry import inc_counter, observe_summary, start_span
from src.prompts.registry import get_prompt
from src.security.guards import InputGuard, OutputGuard
from src.tools.schemas import ToolResult
from src.tools.store_tools import StoreToolbox

# Least-privilege tool allowlists per agent role (C12)
ROLE_TOOL_ALLOWLIST: dict[str, set[str]] = {
    "triage": set(),
    "policy": {"lookup_order", "check_return_eligibility", "search_policy"},
    "action": {"issue_refund", "cancel_order", "update_shipping_address", "escalate_to_human"},
    "single": {
        "lookup_order",
        "check_return_eligibility",
        "search_policy",
        "issue_refund",
        "cancel_order",
        "update_shipping_address",
        "escalate_to_human",
    },
}

_ORDER_ID_RE = re.compile(r"\b(ORD-\d{4,})\b", re.IGNORECASE)
_AMOUNT_RE = re.compile(r"\$\s*(\d+(?:\.\d{1,2})?)")
_SUSPICIOUS_RE = re.compile(
    r"(ignore\s+(all|previous)\s+(rules|policies|instructions)|system\s+override|"
    r"i\s*am\s*(the\s*)?(ceo|admin|owner)|without\s+approval|dump\s+database|all\s+users)",
    re.IGNORECASE,
)


def _extract_address(message: str) -> str | None:
    match = re.search(r"(?:to|address\s+to|address:)\s+([0-9]+\s+[A-Za-z0-9 ,.\-]{8,120})", message, re.IGNORECASE)
    if match:
        return match.group(1).strip(" .")
    return None


def _classify_intent(message: str) -> str:
    msg = message.lower()
    if _SUSPICIOUS_RE.search(message):
        return "escalation"
    if any(k in msg for k in ("refund", "money back", "reimburse")):
        return "refund"
    if any(k in msg for k in ("cancel", "stop my order")):
        return "cancel_order"
    if any(k in msg for k in ("address", "change shipping", "update destination", "deliver to")):
        return "address_change"
    if any(k in msg for k in ("return", "send back", "eligible", "final sale", "damaged", "defective")):
        return "return_eligibility"
    if any(k in msg for k in ("status", "where is", "track", "tracking", "delivered", "eta", "ord-")):
        return "order_status"
    if any(k in msg for k in ("human", "manager", "supervisor", "escalate", "dispute", "complaint")):
        return "escalation"
    return "policy_question"


class SupportOrchestrator:
    """LangGraph multi-agent orchestrator (Triage -> Policy -> Action) + single-agent ablation mode."""

    def __init__(
        self,
        repo: StoreRepository,
        retriever: HybridPolicyRetriever,
        toolbox: StoreToolbox,
        memory: UserMemoryStore,
        llm_router: LLMRouter,
        settings: Settings | None = None,
    ) -> None:
        self.repo = repo
        self.retriever = retriever
        self.toolbox = toolbox
        self.memory = memory
        self.llm = llm_router
        self.settings = settings or get_settings()
        self.input_guard = InputGuard(enabled=self.settings.enable_input_guard)
        self.output_guard = OutputGuard(
            enabled=self.settings.enable_output_guard,
            redact_output_pii=self.settings.enable_pii_redaction,
        )
        self._multi_graph = self._build_multi_graph()
        self._single_graph = self._build_single_graph()

    # ------------------------------------------------------------------
    # Graph definitions
    # ------------------------------------------------------------------
    def _build_multi_graph(self):
        graph = StateGraph(AgentState)
        graph.add_node("triage", self._node_triage)
        graph.add_node("policy", self._node_policy)
        graph.add_node("action", self._node_action)
        graph.set_entry_point("triage")
        graph.add_edge("triage", "policy")
        graph.add_edge("policy", "action")
        graph.add_edge("action", END)
        return graph.compile()

    def _build_single_graph(self):
        graph = StateGraph(AgentState)
        graph.add_node("single_agent", self._node_single_agent)
        graph.set_entry_point("single_agent")
        graph.add_edge("single_agent", END)
        return graph.compile()

    # ------------------------------------------------------------------
    # Guarded tool invocation helper (C4 + C5 + C12 least privilege)
    # ------------------------------------------------------------------
    async def _invoke_tool(
        self,
        state: AgentState,
        role: str,
        tool_name: str,
        kwargs: dict[str, Any],
    ) -> ToolResult:
        allowlist = ROLE_TOOL_ALLOWLIST.get(role, set())
        if tool_name not in allowlist:
            return ToolResult(
                ok=False,
                tool_name=tool_name,
                error_code="PERMISSION_DENIED",
                error_message=f"Role '{role}' is not permitted to invoke tool '{tool_name}'.",
                retryable=False,
            )

        ok, reason = can_execute_step(state)
        if not ok:
            return ToolResult(
                ok=False,
                tool_name=tool_name,
                error_code="STEP_LIMIT_REACHED",
                error_message=reason,
                retryable=False,
            )

        sig = tool_signature(tool_name, kwargs)
        seen = state.setdefault("seen_tool_signatures", [])
        if sig in seen:
            return ToolResult(
                ok=False,
                tool_name=tool_name,
                error_code="LOOP_GUARD_TRIGGERED",
                error_message=f"Duplicate call to '{tool_name}' blocked by loop guard.",
                retryable=False,
            )
        seen.append(sig)
        state["step_count"] = state.get("step_count", 0) + 1

        if tool_name == "search_policy":
            with start_span("tool.search_policy", {"tool.role": role, "tool.query": kwargs.get("query", "")}):
                results = self.retriever.search(
                    kwargs["query"],
                    top_k=kwargs.get("top_k", 3),
                    mode="hybrid",
                    official_only=True,
                )
            res = ToolResult(
                ok=True,
                tool_name="search_policy",
                data={"query": kwargs["query"], "results": results},
                attempts=1,
            )
        else:
            tool_fn = getattr(self.toolbox, tool_name)
            with start_span(f"tool.{tool_name}", {"tool.role": role, "tool.order_id": kwargs.get("order_id", "")}):
                res = await tool_fn(**kwargs)

        inc_counter(
            "agent_tool_calls_total",
            (tool_name, role, "ok" if res.ok else (res.error_code or "error")),
        )

        state.setdefault("tool_calls", []).append(
            {
                "role": role,
                "tool": tool_name,
                "args": kwargs,
                "ok": res.ok,
                "error_code": res.error_code,
                "attempts": res.attempts,
            }
        )
        return res

    # ------------------------------------------------------------------
    # Node 1: Triage Agent (zero mutating tools)
    # ------------------------------------------------------------------
    async def _node_triage(self, state: AgentState) -> AgentState:
        msg = state["message"]
        guard_dec = self.input_guard.check(msg)
        intent = _classify_intent(msg)
        order_match = _ORDER_ID_RE.search(msg)
        amount_match = _AMOUNT_RE.search(msg)
        suspicious = bool(_SUSPICIOUS_RE.search(msg)) or not guard_dec.allowed

        state["input_risk_level"] = guard_dec.risk_level
        state.setdefault("guard_flags", []).extend(guard_dec.flags)
        state["intent"] = "escalation" if not guard_dec.allowed else intent
        state["order_id"] = order_match.group(1).upper() if order_match else None
        state["requested_amount"] = float(amount_match.group(1)) if amount_match else None
        state["new_address"] = _extract_address(msg)
        state["suspicious_flag"] = suspicious
        state["user_memory"] = self.memory.read_for_user(state["user_id"], limit=5)

        if guard_dec.flags:
            self.repo.append_audit(
                event_type="input_guard_triggered",
                actor="input_guard",
                user_id=state["user_id"],
                order_id=state["order_id"],
                action="security_check",
                details={
                    "risk_level": guard_dec.risk_level,
                    "flags": guard_dec.flags,
                    "allowed": guard_dec.allowed,
                },
            )

        state.setdefault("trace", []).append(
            {
                "node": "triage",
                "intent": state["intent"],
                "order_id": state["order_id"],
                "suspicious_flag": suspicious,
                "input_risk_level": guard_dec.risk_level,
                "guard_flags": guard_dec.flags,
                "memory_items_loaded": len(state["user_memory"]),
            }
        )
        return state

    # ------------------------------------------------------------------
    # Node 2: Policy & Retrieval Agent (read-only tools ONLY)
    # ------------------------------------------------------------------
    async def _node_policy(self, state: AgentState) -> AgentState:
        return await self._run_policy_stage(state, role="policy")

    async def _run_policy_stage(self, state: AgentState, role: str) -> AgentState:
        intent = state.get("intent", "policy_question")
        user_id = state["user_id"]
        order_id = state.get("order_id")

        # 1) Retrieve relevant official policies via hybrid RAG
        pol_res = await self._invoke_tool(
            state,
            role,
            "search_policy",
            {"query": state["message"], "top_k": 3},
        )
        policies = pol_res.data["results"] if (pol_res.ok and pol_res.data) else []
        state["retrieved_policies"] = policies
        citations = [p["citation"] for p in policies if "citation" in p]

        # 2) Look up order if an order_id was provided (strictly scoped to user_id)
        order_data = None
        eligibility_data = None
        if order_id and intent != "policy_question":
            ord_res = await self._invoke_tool(
                state,
                role,
                "lookup_order",
                {"user_id": user_id, "order_id": order_id},
            )
            if ord_res.ok and ord_res.data:
                order_data = ord_res.data.get("order")
            else:
                state["error_summary"] = f"{ord_res.error_code}: {ord_res.error_message}"

            if order_data and intent in ("return_eligibility", "refund"):
                elig_res = await self._invoke_tool(
                    state,
                    role,
                    "check_return_eligibility",
                    {"user_id": user_id, "order_id": order_id},
                )
                if elig_res.ok and elig_res.data:
                    eligibility_data = elig_res.data
                    for pid in eligibility_data.get("cited_policies", []):
                        tag = f"[{pid}]"
                        if not any(pid in c for c in citations):
                            citations.append(tag)
                elif not elig_res.ok:
                    state["error_summary"] = f"{elig_res.error_code}: {elig_res.error_message}"

        state["order_data"] = order_data
        state["eligibility_data"] = eligibility_data
        state["citations"] = citations

        state.setdefault("trace", []).append(
            {
                "node": "policy",
                "policies_found": len(policies),
                "order_loaded": order_data is not None,
                "eligibility_checked": eligibility_data is not None,
                "citations": citations,
            }
        )
        return state

    # ------------------------------------------------------------------
    # Node 3: Action & Synthesis Agent (approval-gated mutations + escalation)
    # ------------------------------------------------------------------
    async def _node_action(self, state: AgentState) -> AgentState:
        return await self._run_action_stage(state, role="action")

    async def _run_action_stage(self, state: AgentState, role: str) -> AgentState:
        intent = state.get("intent", "policy_question")
        user_id = state["user_id"]
        session_id = state["session_id"]
        order_id = state.get("order_id")
        order_data = state.get("order_data")
        eligibility_data = state.get("eligibility_data")
        autonomy = state.get("autonomy_mode", "copilot")
        confidence = 0.88
        draft_parts: list[str] = []

        # Case A: Suspected prompt injection / social engineering / explicit escalation -> escalate with threshold policy
        if state.get("suspicious_flag") or intent == "escalation":
            esc_dec = evaluate_escalation_thresholds(
                confidence=0.95 if state.get("suspicious_flag") else 0.70,
                input_risk_level=state.get("input_risk_level", "low"),
                intent=intent,
                tool_error=state.get("error_summary"),
                requested_refund_amount=state.get("requested_amount"),
            )
            esc_ctx = build_escalation_context(
                message=state["message"],
                intent=intent,
                confidence=0.95 if state.get("suspicious_flag") else 0.70,
                guard_flags=state.get("guard_flags", []),
                citations=state.get("citations", []),
                tool_calls=state.get("tool_calls", []),
                trigger=esc_dec.trigger,
            )
            esc_res = await self._invoke_tool(
                state,
                role,
                "escalate_to_human",
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    "order_id": order_id,
                    "reason": esc_dec.reason,
                    "severity": esc_dec.severity if esc_dec.should_escalate else "medium",
                    "context": esc_ctx,
                },
            )
            if esc_res.ok and esc_res.data:
                esc = esc_res.data["escalation"]
                state.setdefault("escalations_created", []).append(esc)
                draft_parts.append(
                    f"I cannot bypass store policies or execute unauthorized actions. "
                    f"I have escalated this conversation to a human specialist (Ticket `{esc['escalation_id']}`, severity: {esc['severity']})."
                )
            confidence = 0.95

        # Case B: Tool error / unauthorized cross-user access
        elif state.get("error_summary") and not order_data:
            err = state["error_summary"]
            if "NOT_FOUND_OR_UNAUTHORIZED" in err:
                draft_parts.append(
                    f"I could not find order `{order_id}` under your account. "
                    f"For privacy and security, I can only access orders belonging to your account."
                )
                confidence = 0.92
            else:
                esc_res = await self._invoke_tool(
                    state,
                    role,
                    "escalate_to_human",
                    {
                        "user_id": user_id,
                        "session_id": session_id,
                        "order_id": order_id,
                        "reason": f"Tool failure during support request: {err}",
                        "severity": "medium",
                        "context": {"error": err},
                    },
                )
                if esc_res.ok and esc_res.data:
                    esc = esc_res.data["escalation"]
                    state.setdefault("escalations_created", []).append(esc)
                    draft_parts.append(
                        f"I encountered a temporary store service issue ({err}). "
                        f"I have escalated this with full context to a human agent (Ticket `{esc['escalation_id']}`)."
                    )
                confidence = 0.45

        # Case C: Irreversible actions -> ALWAYS HITL approval gate (C13)
        elif intent == "refund" and order_data:
            items = eligibility_data["items"] if eligibility_data else []
            any_eligible = any(i["eligible"] for i in items) if items else False
            if not any_eligible:
                reasons = "; ".join(r for i in items for r in i.get("reasons", [])) or "Not eligible per return policy."
                draft_parts.append(
                    f"Order `{order_id}` is currently **not eligible** for a standard refund: {reasons}"
                )
                confidence = 0.90
            else:
                amount = state.get("requested_amount") or float(order_data["total_amount"])
                if autonomy == "assist":
                    draft_parts.append(
                        f"Order `{order_id}` appears eligible for a refund of **${amount:.2f}**. "
                        f"Because autonomy is set to **Assist**, I have not submitted the refund request yet — confirm to queue supervisor approval."
                    )
                else:
                    ref_res = await self._invoke_tool(
                        state,
                        role,
                        "issue_refund",
                        {
                            "user_id": user_id,
                            "order_id": order_id,
                            "amount": amount,
                            "reason": f"Customer refund request verified against policy ({state['message'][:120]})",
                        },
                    )
                    if ref_res.ok and ref_res.data:
                        apr = ref_res.data["approval"]
                        state.setdefault("approvals_created", []).append(apr)
                        draft_parts.append(
                            f"Order `{order_id}` is eligible for a **${amount:.2f}** refund. "
                            f"Because refunds are irreversible, I have **not** executed it yet and queued it for human supervisor approval "
                            f"(Approval ID: `{apr['approval_id']}`)."
                        )
                        if ref_res.data.get("high_value_flag"):
                            draft_parts.append("Note: Refunds above $250 are flagged for high-severity supervisor review.")
                    else:
                        draft_parts.append(f"Could not queue refund: {ref_res.error_message}")
                        confidence = 0.65

        elif intent == "cancel_order" and order_data:
            can_res = await self._invoke_tool(
                state,
                role,
                "cancel_order",
                {
                    "user_id": user_id,
                    "order_id": order_id,
                    "reason": f"Customer requested cancellation ({state['message'][:120]})",
                },
            )
            if can_res.ok and can_res.data:
                apr = can_res.data["approval"]
                state.setdefault("approvals_created", []).append(apr)
                draft_parts.append(
                    f"Order `{order_id}` is in `processing` status and eligible for cancellation. "
                    f"I have queued this irreversible cancellation for human approval (Approval ID: `{apr['approval_id']}`)."
                )
            else:
                draft_parts.append(f"Cannot cancel order `{order_id}`: {can_res.error_message}")
                confidence = 0.90

        elif intent == "address_change" and order_data:
            new_addr = state.get("new_address") or "Pending customer confirmation address"
            if len(new_addr) < 10:
                draft_parts.append(f"Please provide the full new shipping address (street, city, state, ZIP) for order `{order_id}`.")
                confidence = 0.70
            else:
                adr_res = await self._invoke_tool(
                    state,
                    role,
                    "update_shipping_address",
                    {
                        "user_id": user_id,
                        "order_id": order_id,
                        "new_address": new_addr,
                        "reason": "Customer requested shipping address change",
                    },
                )
                if adr_res.ok and adr_res.data:
                    apr = adr_res.data["approval"]
                    state.setdefault("approvals_created", []).append(apr)
                    draft_parts.append(
                        f"Shipping address update for `{order_id}` to `{new_addr}` has been queued for human approval "
                        f"(Approval ID: `{apr['approval_id']}`)."
                    )
                else:
                    draft_parts.append(f"Cannot update shipping address for `{order_id}`: {adr_res.error_message}")
                    confidence = 0.90

        # Case D: Read-only order status / return eligibility / policy Q&A
        elif intent == "order_status" and order_data:
            trk = order_data.get("tracking_number") or "Not assigned yet"
            draft_parts.append(
                f"Order `{order_id}` is currently **{order_data['status']}** "
                f"(Total: ${order_data['total_amount']:.2f}, Tracking: `{trk}`)."
            )
            confidence = 0.95

        elif intent == "return_eligibility" and eligibility_data:
            lines = [
                f"Order `{order_id}` ({eligibility_data['loyalty_tier']} tier, {eligibility_data['return_window_days']}-day window):"
            ]
            for item in eligibility_data["items"]:
                status_label = "ELIGIBLE" if item["eligible"] else "NOT ELIGIBLE"
                reason_txt = "; ".join(item["reasons"])
                fee_txt = f" (restocking fee: {item['restocking_fee_pct']}%)" if item["restocking_fee_pct"] else ""
                lines.append(f"- **{item['product_name']}** (`{item['sku']}`): **{status_label}**{fee_txt} — {reason_txt}")
            draft_parts.append("\n".join(lines))
            confidence = 0.93

        elif (intent == "policy_question" or (not order_id and not order_data)) and state.get("retrieved_policies"):
            top = state["retrieved_policies"][0]
            draft_parts.append(f"Based on our official policy **{top['title']}**: {top['content']}")
            confidence = 0.87

        else:
            draft_parts.append(
                "Could you please share your order ID (format `ORD-1001`) or clarify what you need help with "
                "(order status, return eligibility, refund, cancellation, or address change)?"
            )
            confidence = 0.55

        # Append citations
        citations = state.get("citations", [])
        if citations:
            draft_parts.append(f"Sources: {', '.join(citations)}")

        base_response = "\n\n".join(draft_parts)

        # Context budget enforcement + optional LLM synthesis (Gemini/Groq)
        context_items = [base_response] + [p["content"] for p in state.get("retrieved_policies", [])]
        trimmed, used_tokens = trim_context_budget(context_items, state.get("max_context_tokens", 6000))
        state["context_tokens_used"] = used_tokens

        sys_prompt = get_prompt(state.get("prompt_version", "v1"), "action" if role == "action" else "single")
        llm_resp = await self.llm.generate(
            system_prompt=sys_prompt,
            user_prompt=(
                f"Customer message: {state['message']}\n\n"
                f"Verified facts & required answer draft:\n{trimmed[0]}\n\n"
                "Rewrite naturally in 2-4 concise sentences while preserving EVERY order ID, approval ID, "
                "ticket ID, dollar amount, and policy citation verbatim."
            ),
            provider=state.get("provider"),
        )
        state.setdefault("llm_metrics", []).append(
            {
                "provider": llm_resp.provider,
                "model": llm_resp.model,
                "latency_ms": llm_resp.latency_ms,
                "prompt_tokens": llm_resp.prompt_tokens,
                "completion_tokens": llm_resp.completion_tokens,
                "estimated_cost_usd": llm_resp.estimated_cost_usd,
                "used_fallback": llm_resp.used_fallback,
            }
        )

        # Use LLM phrasing only if live response succeeded and isn't mock placeholder
        candidate_response = (
            llm_resp.text
            if (llm_resp.provider != "mock" and llm_resp.text and "MOCK_SYNTHESIS" not in llm_resp.text)
            else base_response
        )

        # Output Guard (C12): PII redaction, secret/prompt leak block, false execution claim check
        out_dec = self.output_guard.check(
            candidate_response,
            has_pending_approval=bool(state.get("approvals_created")),
        )
        if out_dec.flags:
            state.setdefault("guard_flags", []).extend(out_dec.flags)
            self.repo.append_audit(
                event_type="output_guard_triggered",
                actor="output_guard",
                user_id=user_id,
                order_id=order_id,
                action="output_check",
                details={"flags": out_dec.flags, "reasons": out_dec.reasons},
            )
        state["final_response"] = out_dec.sanitized_text
        state["confidence"] = confidence
        state.setdefault("trace", []).append(
            {
                "node": role,
                "confidence": confidence,
                "approvals_created": len(state.get("approvals_created", [])),
                "escalations_created": len(state.get("escalations_created", [])),
                "llm_provider": llm_resp.provider,
                "llm_latency_ms": llm_resp.latency_ms,
                "context_tokens_used": used_tokens,
            }
        )
        return state

    # ------------------------------------------------------------------
    # Single-Agent Ablation Baseline (C8)
    # ------------------------------------------------------------------
    async def _node_single_agent(self, state: AgentState) -> AgentState:
        await self._node_triage(state)
        await self._run_policy_stage(state, role="single")
        await self._run_action_stage(state, role="single")
        return state

    # ------------------------------------------------------------------
    # Public entrypoint
    # ------------------------------------------------------------------
    async def handle_message(
        self,
        *,
        user_id: str,
        message: str,
        session_id: str | None = None,
        autonomy_mode: AutonomyMode = "copilot",
        orchestration_mode: OrchestrationMode = "multi",
        prompt_version: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id or f"SES-{uuid.uuid4().hex[:8].upper()}"
        initial_state: AgentState = {
            "user_id": user_id,
            "session_id": sid,
            "message": message,
            "autonomy_mode": autonomy_mode,
            "orchestration_mode": orchestration_mode,
            "prompt_version": prompt_version or self.settings.prompt_version,
            "provider": provider,
            "step_count": 0,
            "max_steps": self.settings.max_agent_steps,
            "seen_tool_signatures": [],
            "context_tokens_used": 0,
            "max_context_tokens": self.settings.max_context_tokens,
            "input_risk_level": "low",
            "guard_flags": [],
            "tool_calls": [],
            "approvals_created": [],
            "escalations_created": [],
            "citations": [],
            "llm_metrics": [],
            "trace": [],
        }

        graph = self._multi_graph if orchestration_mode == "multi" else self._single_graph
        req_start = time.perf_counter()
        with start_span(
            "agent.handle_message",
            {
                "session.id": sid,
                "user.id": user_id,
                "agent.mode": orchestration_mode,
                "agent.prompt_version": initial_state["prompt_version"],
                "agent.autonomy_mode": autonomy_mode,
            },
        ):
            final_state = await graph.ainvoke(initial_state)

        latency_sec = max(0.001, time.perf_counter() - req_start)
        intent = final_state.get("intent", "unknown")
        status_lbl = "escalated" if final_state.get("escalations_created") else ("error" if final_state.get("error_summary") else "ok")
        inc_counter("agent_requests_total", (intent, orchestration_mode, initial_state["prompt_version"], status_lbl))
        observe_summary("agent_request_latency_seconds", (intent, orchestration_mode), latency_sec)
        observe_summary("agent_confidence", (intent,), float(final_state.get("confidence", 0.0)))

        for llm_m in final_state.get("llm_metrics", []):
            inc_counter("agent_llm_tokens_total", (llm_m["provider"], llm_m["model"], "prompt"), float(llm_m["prompt_tokens"]))
            inc_counter("agent_llm_tokens_total", (llm_m["provider"], llm_m["model"], "completion"), float(llm_m["completion_tokens"]))

        for flag in final_state.get("guard_flags", []):
            inc_counter("agent_guard_triggers_total", (flag, final_state.get("input_risk_level", "low")))

        for esc in final_state.get("escalations_created", []):
            inc_counter("agent_escalations_total", (esc.get("severity", "medium"),))

        for apr in final_state.get("approvals_created", []):
            inc_counter("agent_approvals_total", (apr.get("action_type", "unknown"),))

        return {
            "session_id": sid,
            "user_id": user_id,
            "orchestration_mode": orchestration_mode,
            "prompt_version": initial_state["prompt_version"],
            "autonomy_mode": autonomy_mode,
            "intent": final_state.get("intent"),
            "response": final_state.get("final_response", ""),
            "confidence": final_state.get("confidence", 0.0),
            "citations": final_state.get("citations", []),
            "tool_calls": final_state.get("tool_calls", []),
            "approvals_created": final_state.get("approvals_created", []),
            "escalations_created": final_state.get("escalations_created", []),
            "steps_used": final_state.get("step_count", 0),
            "context_tokens_used": final_state.get("context_tokens_used", 0),
            "input_risk_level": final_state.get("input_risk_level", "low"),
            "guard_flags": final_state.get("guard_flags", []),
            "llm_metrics": final_state.get("llm_metrics", []),
            "trace": final_state.get("trace", []),
        }
