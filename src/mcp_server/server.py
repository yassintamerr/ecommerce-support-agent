from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.config import get_settings
from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.tools.store_tools import StoreToolbox

settings = get_settings()
seed_database(settings.database_path)

repo = StoreRepository(settings.database_path)
toolbox = StoreToolbox(
    repo,
    timeout_seconds=settings.mcp_tool_timeout_seconds,
    max_retries=settings.mcp_tool_max_retries,
)

mcp = FastMCP("ecommerce-store-tools", host="0.0.0.0", port=8001)


def _dump(result: Any) -> str:
    return json.dumps(result.model_dump(), indent=2)


@mcp.tool()
async def lookup_order(user_id: str, order_id: str) -> str:
    """Look up an order strictly scoped to the authenticated user_id."""
    return _dump(await toolbox.lookup_order(user_id=user_id, order_id=order_id))


@mcp.tool()
async def check_return_eligibility(user_id: str, order_id: str, item_sku: str | None = None) -> str:
    """Evaluate return eligibility based on loyalty window, final-sale, and damaged-item policy."""
    return _dump(
        await toolbox.check_return_eligibility(
            user_id=user_id,
            order_id=order_id,
            item_sku=item_sku,
        )
    )


@mcp.tool()
async def search_policy(query: str, top_k: int = 3) -> str:
    """Search official store policy documents with source_trust metadata."""
    return _dump(await toolbox.search_policy(query=query, top_k=top_k))


@mcp.tool()
async def issue_refund(user_id: str, order_id: str, amount: float, reason: str) -> str:
    """Queue an irreversible refund request for mandatory human supervisor approval."""
    return _dump(
        await toolbox.issue_refund(
            user_id=user_id,
            order_id=order_id,
            amount=amount,
            reason=reason,
        )
    )


@mcp.tool()
async def cancel_order(user_id: str, order_id: str, reason: str) -> str:
    """Queue a processing order cancellation for mandatory human supervisor approval."""
    return _dump(
        await toolbox.cancel_order(
            user_id=user_id,
            order_id=order_id,
            reason=reason,
        )
    )


@mcp.tool()
async def update_shipping_address(user_id: str, order_id: str, new_address: str, reason: str = "Customer requested address change") -> str:
    """Queue a shipping address update (processing orders only) for mandatory human approval."""
    return _dump(
        await toolbox.update_shipping_address(
            user_id=user_id,
            order_id=order_id,
            new_address=new_address,
            reason=reason,
        )
    )


@mcp.tool()
async def escalate_to_human(
    user_id: str,
    session_id: str,
    reason: str,
    severity: str = "medium",
    order_id: str | None = None,
) -> str:
    """Escalate a conversation to a human support specialist with structured context."""
    return _dump(
        await toolbox.escalate_to_human(
            user_id=user_id,
            session_id=session_id,
            order_id=order_id,
            reason=reason,
            severity=severity,
        )
    )


if __name__ == "__main__":
    mcp.run(transport="sse")
