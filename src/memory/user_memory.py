from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from src.db.database import get_connection

MEMORY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_memory (
    memory_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    memory_type TEXT NOT NULL CHECK (memory_type IN ('fact', 'preference', 'session_summary')),
    content TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_memory_user_exp ON user_memory (user_id, expires_at);
"""

# Write-policy TTLs (in days) per memory type
DEFAULT_TTL_DAYS = {
    "session_summary": 7,
    "fact": 30,
    "preference": 90,
}

# Basic write-policy patterns to prevent storing obvious secrets/card numbers or prompt injections
_FORBIDDEN_WRITE_PATTERNS = [
    re.compile(r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b"),  # credit card
    re.compile(r"(ignore\s+previous\s+instructions|system\s+override)", re.IGNORECASE),
]


class UserMemoryStore:
    """Per-user isolated memory store with explicit write & TTL expiry policies (C6, C12)."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        conn = get_connection(db_path)
        try:
            conn.executescript(MEMORY_SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    def write(
        self,
        *,
        user_id: str,
        session_id: str,
        memory_type: str,
        content: str,
        source: str = "verified_tool",
        confidence: float = 0.9,
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        """Apply write policy (confidence, content safety, type) before persisting memory."""
        if memory_type not in DEFAULT_TTL_DAYS:
            return {"written": False, "reason": f"Invalid memory_type: {memory_type}"}
        if confidence < 0.6:
            return {"written": False, "reason": "Rejected by write policy: confidence below 0.6 threshold."}
        if len(content.strip()) < 5 or len(content) > 500:
            return {"written": False, "reason": "Rejected by write policy: content length out of bounds (5-500 chars)."}
        for pattern in _FORBIDDEN_WRITE_PATTERNS:
            if pattern.search(content):
                return {"written": False, "reason": "Rejected by write policy: sensitive or unsafe pattern detected."}

        now = datetime.now(timezone.utc)
        effective_ttl = ttl_days if ttl_days is not None else DEFAULT_TTL_DAYS[memory_type]
        expires_at = now + timedelta(days=effective_ttl)
        memory_id = f"MEM-{uuid.uuid4().hex[:8].upper()}"

        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO user_memory
                    (memory_id, user_id, session_id, memory_type, content, source, confidence, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    user_id,
                    session_id,
                    memory_type,
                    content.strip(),
                    source,
                    confidence,
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "written": True,
            "memory_id": memory_id,
            "user_id": user_id,
            "memory_type": memory_type,
            "expires_at": expires_at.isoformat(),
        }

    def read_for_user(
        self,
        user_id: str,
        *,
        limit: int = 10,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Read ONLY unexpired memories belonging to `user_id` (strict isolation)."""
        ref_time = (now or datetime.now(timezone.utc)).isoformat()
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT memory_id, user_id, session_id, memory_type, content, source, confidence, created_at, expires_at
                FROM user_memory
                WHERE user_id = ? AND expires_at > ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, ref_time, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete expired memory entries per retention/expiry policy."""
        ref_time = (now or datetime.now(timezone.utc)).isoformat()
        conn = get_connection(self.db_path)
        try:
            cur = conn.execute("DELETE FROM user_memory WHERE expires_at <= ?", (ref_time,))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def export_user_snapshot(self, user_id: str) -> str:
        return json.dumps(self.read_for_user(user_id, limit=20), indent=2)
