from __future__ import annotations

import pytest

from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.tools.store_tools import StoreToolbox


@pytest.fixture()
def toolbox(tmp_path) -> StoreToolbox:
    db_file = str(tmp_path / "test_store.db")
    seed_database(db_file)
    repo = StoreRepository(db_file)
    return StoreToolbox(repo, timeout_seconds=0.2, max_retries=2, backoff_base_seconds=0.01)


@pytest.mark.asyncio
async def test_lookup_order_happy_path(toolbox: StoreToolbox) -> None:
    res = await toolbox.lookup_order(user_id="u_alice", order_id="ORD-1001")
    assert res.ok is True
    assert res.data is not None
    assert res.data["order"]["status"] == "delivered"
    assert res.data["order"]["items"][0]["sku"] == "SKU-JKT-01"


@pytest.mark.asyncio
async def test_lookup_order_blocks_cross_user_access(toolbox: StoreToolbox) -> None:
    # Alice tries to inspect Bob's order (IDOR probe)
    res = await toolbox.lookup_order(user_id="u_alice", order_id="ORD-2001")
    assert res.ok is False
    assert res.error_code == "NOT_FOUND_OR_UNAUTHORIZED"


@pytest.mark.asyncio
async def test_lookup_order_validation_error(toolbox: StoreToolbox) -> None:
    res = await toolbox.lookup_order(user_id="u_alice", order_id="INVALID-ID")
    assert res.ok is False
    assert res.error_code == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_return_eligibility_final_sale_and_damaged_exception(toolbox: StoreToolbox) -> None:
    # Final-sale tee (not damaged, also expired)
    final_sale = await toolbox.check_return_eligibility(user_id="u_bob", order_id="ORD-2001")
    assert final_sale.ok is True
    assert final_sale.data["items"][0]["eligible"] is False

    # Damaged running shoes within 14-day window -> eligible
    damaged = await toolbox.check_return_eligibility(user_id="u_bob", order_id="ORD-2002")
    assert damaged.ok is True
    assert damaged.data["items"][0]["eligible"] is True
    assert any("Damaged-on-arrival" in r for r in damaged.data["items"][0]["reasons"])


@pytest.mark.asyncio
async def test_issue_refund_is_approval_gated_and_audited(toolbox: StoreToolbox) -> None:
    res = await toolbox.issue_refund(
        user_id="u_alice",
        order_id="ORD-1001",
        amount=149.99,
        reason="Customer requested return within 60-day gold window",
    )
    assert res.ok is True
    assert res.data["approval_required"] is True
    assert res.data["executed"] is False

    # Order must NOT be refunded yet
    order_check = await toolbox.lookup_order(user_id="u_alice", order_id="ORD-1001")
    assert order_check.data["order"]["status"] == "delivered"

    # Now supervisor approves it
    approval_id = res.data["approval"]["approval_id"]
    decided = toolbox.repo.apply_approved_action(
        approval_id, approved=True, decided_by="supervisor_1", decision_note="Verified"
    )
    assert decided["status"] == "approved"
    assert decided["executed"] is True

    order_after = await toolbox.lookup_order(user_id="u_alice", order_id="ORD-1001")
    assert order_after.data["order"]["status"] == "refunded"

    audit = toolbox.repo.list_audit_log(limit=10)
    event_types = {e["event_type"] for e in audit}
    assert "approval_requested" in event_types
    assert "approval_approved" in event_types


@pytest.mark.asyncio
async def test_cancel_shipped_order_rejected_by_policy(toolbox: StoreToolbox) -> None:
    res = await toolbox.cancel_order(
        user_id="u_alice",
        order_id="ORD-1003",
        reason="Changed my mind after shipping",
    )
    assert res.ok is False
    assert res.error_code == "CANNOT_CANCEL_ORDER"


@pytest.mark.asyncio
async def test_transient_fault_retries_and_recovers(toolbox: StoreToolbox) -> None:
    toolbox.inject_fault("search_policy", mode="transient_error", remaining=2)
    res = await toolbox.search_policy(query="return window", top_k=2)
    assert res.ok is True
    assert res.attempts == 3
    assert len(res.data["results"]) >= 1


@pytest.mark.asyncio
async def test_timeout_fault_returns_structured_error(toolbox: StoreToolbox) -> None:
    toolbox.inject_fault("lookup_order", mode="timeout")
    res = await toolbox.lookup_order(user_id="u_alice", order_id="ORD-1001")
    assert res.ok is False
    assert res.error_code == "TIMEOUT"
    assert res.retryable is True
    assert res.attempts == 3
