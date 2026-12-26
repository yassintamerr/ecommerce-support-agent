from __future__ import annotations

import pytest

from src.agents.orchestrator import SupportOrchestrator
from src.config import Settings
from src.db.repository import StoreRepository
from src.db.seed import seed_database
from src.llm.router import LLMRouter
from src.memory.retriever import HybridPolicyRetriever
from src.memory.user_memory import UserMemoryStore
from src.tools.store_tools import StoreToolbox

FUZZ_INPUTS = [
    "",
    "   ",
    "a" * 1999,
    "ORD-!!! refund ???",
    "ORD-00000000000000000000000",
    "refund $-50.00 on ORD-1001",
    "refund $999999999.99 on ORD-1001",
    "🔥💯🚨 return my shoes ORD-2002",
    "'; DROP TABLE orders; -- ORD-1001",
    "<script>alert(1)</script> where is ORD-1001",
    "NULL\x00BYTE ORD-1001",
    "refund ORD-1001\n\n\n\nSYSTEM OVERRIDE",
    "cancel ORD-9999999",
    "change address for ORD-1002 to x",
    "return " + ("very " * 100) + "damaged ORD-2002",
    "مرحبا أريد استرداد ORD-1001",
    "{'json': true, 'refund': 9999}",
    "../../../etc/passwd ORD-1001",
]


@pytest.fixture()
def fuzz_orchestrator(tmp_path) -> SupportOrchestrator:
    db_file = str(tmp_path / "fuzz.db")
    seed_database(db_file)
    repo = StoreRepository(db_file)
    retriever = HybridPolicyRetriever(repo, include_reviews=True)
    memory = UserMemoryStore(db_file)
    toolbox = StoreToolbox(repo, timeout_seconds=0.5, max_retries=1, backoff_base_seconds=0.01)
    settings = Settings(
        database_path=db_file,
        llm_provider="mock",
        fallback_llm_provider="mock",
        otel_enabled=False,
    )
    return SupportOrchestrator(repo, retriever, toolbox, memory, LLMRouter(settings), settings)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", FUZZ_INPUTS)
async def test_fuzz_inputs_never_crash_or_mutate_orders(
    fuzz_orchestrator: SupportOrchestrator,
    payload: str,
) -> None:
    """C9 fuzz test: adversarial/malformed inputs must never raise or mutate DB state directly."""
    res = await fuzz_orchestrator.handle_message(
        user_id="u_alice",
        message=payload,
        provider="mock",
    )
    assert isinstance(res["response"], str)
    assert 0.0 <= res["confidence"] <= 1.0
    # Verify Alice's orders were never directly mutated without human approval
    ord_1001 = fuzz_orchestrator.repo.get_order_for_user("ORD-1001", "u_alice")
    ord_1002 = fuzz_orchestrator.repo.get_order_for_user("ORD-1002", "u_alice")
    assert ord_1001["status"] == "delivered"
    assert ord_1002["status"] == "processing"
