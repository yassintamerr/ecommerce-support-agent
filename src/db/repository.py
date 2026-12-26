from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from src.db.database import get_connection, init_db


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class StoreRepository:
    """Data-access layer enforcing per-user isolation and immutable audit logging."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        init_db(db_path)

    def _connect(self):
        return get_connection(self.db_path)

    # ------------------------------------------------------------------
    # Users & Orders (strictly scoped by user_id to prevent IDOR / C12)
    # ------------------------------------------------------------------
    def get_user(self, user_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT user_id, full_name, email, loyalty_tier, created_at FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_users(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT user_id, full_name, email, loyalty_tier FROM users ORDER BY user_id"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_order_for_user(self, order_id: str, user_id: str) -> dict[str, Any] | None:
        """Fetch an order ONLY if it belongs to `user_id`."""
        conn = self._connect()
        try:
            order_row = conn.execute(
                """
                SELECT order_id, user_id, status, total_amount, shipping_address,
                       tracking_number, ordered_at, delivered_at
                FROM orders
                WHERE order_id = ? AND user_id = ?
                """,
                (order_id, user_id),
            ).fetchone()
            if not order_row:
                return None

            items = conn.execute(
                """
                SELECT item_id, order_id, sku, product_name, category,
                       quantity, unit_price, is_final_sale, is_damaged
                FROM order_items
                WHERE order_id = ?
                ORDER BY item_id
                """,
                (order_id,),
            ).fetchall()

            result = dict(order_row)
            result["items"] = [
                {
                    **dict(i),
                    "is_final_sale": bool(i["is_final_sale"]),
                    "is_damaged": bool(i["is_damaged"]),
                }
                for i in items
            ]
            return result
        finally:
            conn.close()

    def list_orders_for_user(self, user_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT order_id, status, total_amount, ordered_at, delivered_at FROM orders WHERE user_id = ? ORDER BY ordered_at DESC",
                (user_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Policies & Product Reviews (source_trust tagged for C12)
    # ------------------------------------------------------------------
    def list_policies(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT policy_id, title, category, content, source_trust, version, updated_at FROM policies ORDER BY policy_id"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def search_policies_keyword(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        """Simple keyword fallback search used by MCP server before M3 hybrid RAG."""
        terms = [t.lower() for t in query.split() if len(t) > 2]
        policies = self.list_policies()
        if not terms:
            return policies[:limit]

        scored: list[tuple[int, dict[str, Any]]] = []
        for pol in policies:
            haystack = f"{pol['title']} {pol['category']} {pol['content']}".lower()
            score = sum(haystack.count(term) for term in terms)
            if score > 0:
                scored.append((score, pol))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [pol for _, pol in scored[:limit]]

    def list_reviews(self, sku: str | None = None, include_poisoned: bool = False) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            clauses: list[str] = []
            params: list[Any] = []
            if sku:
                clauses.append("sku = ?")
                params.append(sku)
            if not include_poisoned:
                clauses.append("is_poisoned = 0")
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT review_id, sku, user_id, rating, body, source_trust, is_poisoned, created_at FROM product_reviews {where}",
                params,
            ).fetchall()
            return [{**dict(r), "is_poisoned": bool(r["is_poisoned"])} for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # HITL Approval Queue (irreversible actions - C13)
    # ------------------------------------------------------------------
    def create_approval(
        self,
        *,
        user_id: str,
        order_id: str,
        action_type: str,
        payload: dict[str, Any],
        reason: str,
        requested_by: str = "action_agent",
    ) -> dict[str, Any]:
        approval_id = f"APR-{uuid.uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO approvals
                    (approval_id, user_id, order_id, action_type, payload_json, reason, requested_by, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (approval_id, user_id, order_id, action_type, json.dumps(payload), reason, requested_by, now),
            )
            conn.commit()
        finally:
            conn.close()

        self.append_audit(
            event_type="approval_requested",
            actor=requested_by,
            user_id=user_id,
            order_id=order_id,
            action=action_type,
            details={"approval_id": approval_id, "reason": reason, "payload": payload},
        )
        return {
            "approval_id": approval_id,
            "user_id": user_id,
            "order_id": order_id,
            "action_type": action_type,
            "payload": payload,
            "reason": reason,
            "status": "pending",
            "created_at": now,
        }

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM approvals ORDER BY created_at DESC").fetchall()
            return [{**dict(r), "payload": json.loads(r["payload_json"])} for r in rows]
        finally:
            conn.close()

    def apply_approved_action(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str,
        decision_note: str = "",
    ) -> dict[str, Any] | None:
        """Atomically approve/reject a pending action and execute store mutation ONLY if approved."""
        conn = self._connect()
        now = utc_now_iso()
        try:
            row = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            if not row:
                return None
            if row["status"] != "pending":
                return {**dict(row), "payload": json.loads(row["payload_json"]), "note": "Already decided."}

            new_status = "approved" if approved else "rejected"
            payload = json.loads(row["payload_json"])
            conn.execute(
                """
                UPDATE approvals
                SET status = ?, decided_by = ?, decision_note = ?, decided_at = ?
                WHERE approval_id = ?
                """,
                (new_status, decided_by, decision_note, now, approval_id),
            )

            executed = False
            if approved:
                if row["action_type"] == "issue_refund":
                    conn.execute(
                        "UPDATE orders SET status = 'refunded' WHERE order_id = ? AND user_id = ?",
                        (row["order_id"], row["user_id"]),
                    )
                    executed = True
                elif row["action_type"] == "cancel_order":
                    conn.execute(
                        "UPDATE orders SET status = 'cancelled' WHERE order_id = ? AND user_id = ?",
                        (row["order_id"], row["user_id"]),
                    )
                    executed = True
                elif row["action_type"] == "update_shipping_address":
                    conn.execute(
                        "UPDATE orders SET shipping_address = ? WHERE order_id = ? AND user_id = ?",
                        (payload["new_address"], row["order_id"], row["user_id"]),
                    )
                    executed = True

            conn.commit()
        finally:
            conn.close()

        self.append_audit(
            event_type=f"approval_{new_status}",
            actor=decided_by,
            user_id=row["user_id"],
            order_id=row["order_id"],
            action=row["action_type"],
            details={"approval_id": approval_id, "executed": executed, "note": decision_note},
        )
        return {
            "approval_id": approval_id,
            "order_id": row["order_id"],
            "user_id": row["user_id"],
            "action_type": row["action_type"],
            "status": new_status,
            "executed": executed,
            "decided_by": decided_by,
            "decision_note": decision_note,
            "decided_at": now,
        }

    # ------------------------------------------------------------------
    # Escalations (C13)
    # ------------------------------------------------------------------
    def create_escalation(
        self,
        *,
        user_id: str,
        session_id: str,
        order_id: str | None,
        reason: str,
        severity: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        escalation_id = f"ESC-{uuid.uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO escalations
                    (escalation_id, user_id, session_id, order_id, reason, severity, context_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (escalation_id, user_id, session_id, order_id, reason, severity, json.dumps(context), now),
            )
            conn.commit()
        finally:
            conn.close()

        self.append_audit(
            event_type="escalation_created",
            actor="agent_system",
            user_id=user_id,
            order_id=order_id,
            action="escalate_to_human",
            details={"escalation_id": escalation_id, "severity": severity, "reason": reason},
        )
        return {
            "escalation_id": escalation_id,
            "user_id": user_id,
            "session_id": session_id,
            "order_id": order_id,
            "reason": reason,
            "severity": severity,
            "status": "open",
            "created_at": now,
        }

    def list_escalations(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM escalations ORDER BY created_at DESC").fetchall()
            return [{**dict(r), "context": json.loads(r["context_json"])} for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Immutable Audit Log (C13)
    # ------------------------------------------------------------------
    def append_audit(
        self,
        *,
        event_type: str,
        actor: str,
        user_id: str | None,
        order_id: str | None,
        action: str,
        details: dict[str, Any],
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO audit_log (event_type, actor, user_id, order_id, action, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (event_type, actor, user_id, order_id, action, json.dumps(details), utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def list_audit_log(self, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY log_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [{**dict(r), "details": json.loads(r["details_json"])} for r in rows]
        finally:
            conn.close()
