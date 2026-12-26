from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class ToolResult(BaseModel):
    """Structured tool return envelope so failures are never swallowed or unparseable."""

    ok: bool
    tool_name: str
    data: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    attempts: int = 1


class LookupOrderInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., pattern=r"^ORD-\d{4,}$")


class CheckReturnEligibilityInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., pattern=r"^ORD-\d{4,}$")
    item_sku: str | None = Field(default=None, max_length=64)


class SearchPolicyInput(BaseModel):
    query: str = Field(..., min_length=2, max_length=300)
    top_k: int = Field(default=3, ge=1, le=5)


class IssueRefundInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., pattern=r"^ORD-\d{4,}$")
    amount: float = Field(..., gt=0, le=5000)
    reason: str = Field(..., min_length=5, max_length=500)


class CancelOrderInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., pattern=r"^ORD-\d{4,}$")
    reason: str = Field(..., min_length=5, max_length=500)


class UpdateShippingAddressInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    order_id: str = Field(..., pattern=r"^ORD-\d{4,}$")
    new_address: str = Field(..., min_length=10, max_length=300)
    reason: str = Field(default="Customer requested address change", min_length=5, max_length=500)


class EscalateToHumanInput(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    session_id: str = Field(..., min_length=1, max_length=128)
    order_id: str | None = Field(default=None, pattern=r"^ORD-\d{4,}$")
    reason: str = Field(..., min_length=5, max_length=500)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    context: dict[str, Any] = Field(default_factory=dict)
