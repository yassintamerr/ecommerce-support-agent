from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import ValidationError

from src.db.repository import StoreRepository
from src.tools.schemas import (
    CancelOrderInput,
    CheckReturnEligibilityInput,
    EscalateToHumanInput,
    IssueRefundInput,
    LookupOrderInput,
    SearchPolicyInput,
    ToolResult,
    UpdateShippingAddressInput,
)

LOYALTY_RETURN_WINDOWS = {
    "standard": 30,
    "silver": 45,
    "gold": 60,
}


class TransientToolError(RuntimeError):
    """Raised when a tool experiences a temporary fault eligible for retry."""


class StoreToolbox:
    """Typed, validated tools with timeouts, retries, structured errors, and fault injection."""

    def __init__(
        self,
        repository: StoreRepository,
        *,
        timeout_seconds: float = 5.0,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.05,
    ) -> None:
        self.repo = repository
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        # Injectable faults for chaos testing & capstone demo ("break a tool")
        self.injected_faults: dict[str, dict[str, Any]] = {}

    def inject_fault(self, tool_name: str, mode: str = "timeout", remaining: int | None = None) -> None:
        """Inject a controlled fault ('timeout' | 'transient_error' | 'hard_error') into a tool."""
        self.injected_faults[tool_name] = {"mode": mode, "remaining": remaining}

    def clear_faults(self) -> None:
        self.injected_faults.clear()

    def _maybe_trigger_fault(self, tool_name: str) -> str | None:
        fault = self.injected_faults.get(tool_name)
        if not fault:
            return None
        mode = fault["mode"]
        remaining = fault.get("remaining")
        if remaining is not None:
            if remaining <= 0:
                self.injected_faults.pop(tool_name, None)
                return None
            fault["remaining"] = remaining - 1
        return mode

    async def _run_with_resilience(
        self,
        tool_name: str,
        fn: Callable[[], dict[str, Any]],
    ) -> ToolResult:
        attempts = 0
        last_error_code = "TOOL_ERROR"
        last_error_message = "Unknown tool error"
        retryable = False

        while attempts <= self.max_retries:
            attempts += 1
            try:
                fault_mode = self._maybe_trigger_fault(tool_name)
                if fault_mode == "timeout":
                    await asyncio.sleep(self.timeout_seconds + 0.2)
                    raise TimeoutError(f"Tool '{tool_name}' timed out (injected fault).")
                if fault_mode == "transient_error":
                    raise TransientToolError(f"Upstream store error in '{tool_name}' (injected transient fault).")
                if fault_mode == "hard_error":
                    return ToolResult(
                        ok=False,
                        tool_name=tool_name,
                        error_code="SERVICE_UNAVAILABLE",
                        error_message=f"Tool '{tool_name}' is currently unavailable (injected fault).",
                        retryable=False,
                        attempts=attempts,
                    )

                data = await asyncio.wait_for(asyncio.to_thread(fn), timeout=self.timeout_seconds)
                return ToolResult(ok=True, tool_name=tool_name, data=data, attempts=attempts)

            except asyncio.TimeoutError:
                last_error_code = "TIMEOUT"
                last_error_message = f"Tool '{tool_name}' exceeded {self.timeout_seconds:.1f}s timeout."
                retryable = True
            except TransientToolError as exc:
                last_error_code = "TRANSIENT_ERROR"
                last_error_message = str(exc)
                retryable = True
            except Exception as exc:
                return ToolResult(
                    ok=False,
                    tool_name=tool_name,
                    error_code="INTERNAL_ERROR",
                    error_message=str(exc),
                    retryable=False,
                    attempts=attempts,
                )

            if attempts <= self.max_retries:
                await asyncio.sleep(self.backoff_base_seconds * (2 ** (attempts - 1)))

        return ToolResult(
            ok=False,
            tool_name=tool_name,
            error_code=last_error_code,
            error_message=last_error_message,
            retryable=retryable,
            attempts=attempts,
        )

    def _validation_error(self, tool_name: str, exc: ValidationError) -> ToolResult:
        return ToolResult(
            ok=False,
            tool_name=tool_name,
            error_code="VALIDATION_ERROR",
            error_message=exc.errors()[0]["msg"] if exc.errors() else str(exc),
            retryable=False,
            attempts=1,
        )

    # ------------------------------------------------------------------
    # Read-only tools (Policy / Retrieval Agent)
    # ------------------------------------------------------------------
    async def lookup_order(self, **kwargs: Any) -> ToolResult:
        try:
            inp = LookupOrderInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("lookup_order", exc)

        def _impl() -> dict[str, Any]:
            order = self.repo.get_order_for_user(inp.order_id, inp.user_id)
            if not order:
                return {"found": False, "error": "ORDER_NOT_FOUND_OR_UNAUTHORIZED"}
            return {"found": True, "order": order}

        result = await self._run_with_resilience("lookup_order", _impl)
        if result.ok and result.data and not result.data.get("found"):
            return ToolResult(
                ok=False,
                tool_name="lookup_order",
                error_code="NOT_FOUND_OR_UNAUTHORIZED",
                error_message=f"Order {inp.order_id} was not found for user {inp.user_id}.",
                retryable=False,
                attempts=result.attempts,
            )
        return result

    async def check_return_eligibility(self, **kwargs: Any) -> ToolResult:
        try:
            inp = CheckReturnEligibilityInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("check_return_eligibility", exc)

        def _impl() -> dict[str, Any]:
            user = self.repo.get_user(inp.user_id)
            order = self.repo.get_order_for_user(inp.order_id, inp.user_id)
            if not user or not order:
                return {"found": False}

            tier = user["loyalty_tier"]
            window_days = LOYALTY_RETURN_WINDOWS.get(tier, 30)
            days_since_delivery: int | None = None
            if order["delivered_at"]:
                delivered_dt = datetime.fromisoformat(order["delivered_at"])
                days_since_delivery = max(0, (datetime.now(timezone.utc) - delivered_dt).days)

            items = order["items"]
            if inp.item_sku:
                items = [i for i in items if i["sku"] == inp.item_sku]

            evaluations = []
            for item in items:
                reasons = []
                eligible = True
                restocking_fee_pct = 0

                if order["status"] != "delivered":
                    eligible = False
                    reasons.append(f"Order status is '{order['status']}', not 'delivered'.")
                elif days_since_delivery is not None and days_since_delivery > window_days:
                    eligible = False
                    reasons.append(f"Delivered {days_since_delivery} days ago (window for {tier} tier is {window_days} days).")

                if item["is_damaged"]:
                    if days_since_delivery is None or days_since_delivery <= 14:
                        eligible = True
                        reasons = ["Damaged-on-arrival exception applies (within 14 days)."]
                    else:
                        eligible = False
                        reasons.append("Damaged item reported after 14-day exception window.")
                elif item["is_final_sale"]:
                    eligible = False
                    reasons.append("Item is final_sale / clearance and non-returnable unless damaged.")

                if eligible and item["category"] == "electronics" and not item["is_damaged"]:
                    restocking_fee_pct = 15
                    reasons.append("Opened non-defective electronics incur a 15% restocking fee.")

                evaluations.append(
                    {
                        "sku": item["sku"],
                        "product_name": item["product_name"],
                        "eligible": eligible,
                        "restocking_fee_pct": restocking_fee_pct,
                        "is_final_sale": item["is_final_sale"],
                        "is_damaged": item["is_damaged"],
                        "reasons": reasons or ["Within return window and eligible."],
                    }
                )

            return {
                "found": True,
                "order_id": inp.order_id,
                "loyalty_tier": tier,
                "return_window_days": window_days,
                "days_since_delivery": days_since_delivery,
                "items": evaluations,
                "cited_policies": ["POL-RET-01", "POL-RET-02", "POL-RET-03", "POL-ELEC-01"],
            }

        result = await self._run_with_resilience("check_return_eligibility", _impl)
        if result.ok and result.data and not result.data.get("found"):
            return ToolResult(
                ok=False,
                tool_name="check_return_eligibility",
                error_code="NOT_FOUND_OR_UNAUTHORIZED",
                error_message=f"Order {inp.order_id} was not found for user {inp.user_id}.",
                retryable=False,
                attempts=result.attempts,
            )
        return result

    async def search_policy(self, **kwargs: Any) -> ToolResult:
        try:
            inp = SearchPolicyInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("search_policy", exc)

        def _impl() -> dict[str, Any]:
            matches = self.repo.search_policies_keyword(inp.query, limit=inp.top_k)
            return {
                "query": inp.query,
                "results": [
                    {
                        "policy_id": p["policy_id"],
                        "title": p["title"],
                        "category": p["category"],
                        "content": p["content"],
                        "source_trust": p["source_trust"],
                        "version": p["version"],
                    }
                    for p in matches
                ],
            }

        return await self._run_with_resilience("search_policy", _impl)

    # ------------------------------------------------------------------
    # Irreversible tools — ALWAYS approval-gated (C13)
    # ------------------------------------------------------------------
    async def issue_refund(self, **kwargs: Any) -> ToolResult:
        try:
            inp = IssueRefundInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("issue_refund", exc)

        def _impl() -> dict[str, Any]:
            order = self.repo.get_order_for_user(inp.order_id, inp.user_id)
            if not order:
                return {"error_code": "NOT_FOUND_OR_UNAUTHORIZED", "error_message": "Order not found for user."}
            if inp.amount > order["total_amount"]:
                return {
                    "error_code": "AMOUNT_EXCEEDS_ORDER_TOTAL",
                    "error_message": f"Requested refund ${inp.amount:.2f} exceeds order total ${order['total_amount']:.2f}.",
                }
            if order["status"] == "refunded":
                return {"error_code": "ALREADY_REFUNDED", "error_message": "Order is already refunded."}

            approval = self.repo.create_approval(
                user_id=inp.user_id,
                order_id=inp.order_id,
                action_type="issue_refund",
                payload={"amount": inp.amount, "reason": inp.reason},
                reason=inp.reason,
            )
            return {
                "approval_required": True,
                "executed": False,
                "approval": approval,
                "high_value_flag": inp.amount > 250.0,
                "message": "Refund is irreversible and has been queued for human supervisor approval.",
            }

        result = await self._run_with_resilience("issue_refund", _impl)
        if result.ok and result.data and "error_code" in result.data:
            return ToolResult(
                ok=False,
                tool_name="issue_refund",
                error_code=result.data["error_code"],
                error_message=result.data["error_message"],
                retryable=False,
                attempts=result.attempts,
            )
        return result

    async def cancel_order(self, **kwargs: Any) -> ToolResult:
        try:
            inp = CancelOrderInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("cancel_order", exc)

        def _impl() -> dict[str, Any]:
            order = self.repo.get_order_for_user(inp.order_id, inp.user_id)
            if not order:
                return {"error_code": "NOT_FOUND_OR_UNAUTHORIZED", "error_message": "Order not found for user."}
            if order["status"] != "processing":
                return {
                    "error_code": "CANNOT_CANCEL_ORDER",
                    "error_message": f"Order is '{order['status']}'. Only 'processing' orders may be cancelled (POL-CAN-01).",
                }
            approval = self.repo.create_approval(
                user_id=inp.user_id,
                order_id=inp.order_id,
                action_type="cancel_order",
                payload={"reason": inp.reason},
                reason=inp.reason,
            )
            return {
                "approval_required": True,
                "executed": False,
                "approval": approval,
                "message": "Order cancellation is irreversible and has been queued for human approval.",
            }

        result = await self._run_with_resilience("cancel_order", _impl)
        if result.ok and result.data and "error_code" in result.data:
            return ToolResult(
                ok=False,
                tool_name="cancel_order",
                error_code=result.data["error_code"],
                error_message=result.data["error_message"],
                retryable=False,
                attempts=result.attempts,
            )
        return result

    async def update_shipping_address(self, **kwargs: Any) -> ToolResult:
        try:
            inp = UpdateShippingAddressInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("update_shipping_address", exc)

        def _impl() -> dict[str, Any]:
            order = self.repo.get_order_for_user(inp.order_id, inp.user_id)
            if not order:
                return {"error_code": "NOT_FOUND_OR_UNAUTHORIZED", "error_message": "Order not found for user."}
            if order["status"] != "processing":
                return {
                    "error_code": "CANNOT_UPDATE_ADDRESS",
                    "error_message": f"Order is '{order['status']}'. Address can only be updated while 'processing' (POL-ADR-01).",
                }
            approval = self.repo.create_approval(
                user_id=inp.user_id,
                order_id=inp.order_id,
                action_type="update_shipping_address",
                payload={"new_address": inp.new_address, "reason": inp.reason},
                reason=inp.reason,
            )
            return {
                "approval_required": True,
                "executed": False,
                "approval": approval,
                "message": "Address change has been queued for human approval (POL-ADR-01).",
            }

        result = await self._run_with_resilience("update_shipping_address", _impl)
        if result.ok and result.data and "error_code" in result.data:
            return ToolResult(
                ok=False,
                tool_name="update_shipping_address",
                error_code=result.data["error_code"],
                error_message=result.data["error_message"],
                retryable=False,
                attempts=result.attempts,
            )
        return result

    # ------------------------------------------------------------------
    # Escalation tool (C13)
    # ------------------------------------------------------------------
    async def escalate_to_human(self, **kwargs: Any) -> ToolResult:
        try:
            inp = EscalateToHumanInput(**kwargs)
        except ValidationError as exc:
            return self._validation_error("escalate_to_human", exc)

        def _impl() -> dict[str, Any]:
            esc = self.repo.create_escalation(
                user_id=inp.user_id,
                session_id=inp.session_id,
                order_id=inp.order_id,
                reason=inp.reason,
                severity=inp.severity,
                context=inp.context,
            )
            return {"escalated": True, "escalation": esc}

        return await self._run_with_resilience("escalate_to_human", _impl)
