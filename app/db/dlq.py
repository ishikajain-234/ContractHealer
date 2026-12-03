import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.config import DB_PATH


def _get_utc_now() -> str:
    """Return ISO 8601 formatted UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def get_db_connection(db_path: str = DB_PATH) -> sqlite3.Connection:
    """Create a SQLite connection configured with row factory for dictionary access."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str = DB_PATH) -> None:
    """Initialize the Dead-Letter Queue (DLQ) and Adapter Registry tables."""
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dead_letter_queue (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                payload TEXT NOT NULL,
                error_message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                retry_count INTEGER NOT NULL DEFAULT 0,
                adapter_code TEXT,
                confidence_score REAL,
                reasoning_trace TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS adapter_registry (
                source TEXT PRIMARY KEY,
                adapter_code TEXT NOT NULL,
                confidence_score REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'canary',
                canary_target INTEGER NOT NULL DEFAULT 3,
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                metadata TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_used_at TEXT
            )
            """
        )
        conn.commit()

        # Check and migrate columns in dead_letter_queue
        cursor = conn.execute("PRAGMA table_info(dead_letter_queue)")
        dlq_cols = [row[1] for row in cursor.fetchall()]
        if "confidence_score" not in dlq_cols:
            conn.execute("ALTER TABLE dead_letter_queue ADD COLUMN confidence_score REAL")
        if "reasoning_trace" not in dlq_cols:
            conn.execute("ALTER TABLE dead_letter_queue ADD COLUMN reasoning_trace TEXT")

        # Check and migrate columns in adapter_registry
        cursor_ad = conn.execute("PRAGMA table_info(adapter_registry)")
        ad_cols = [row[1] for row in cursor_ad.fetchall()]
        if "status" not in ad_cols:
            conn.execute("ALTER TABLE adapter_registry ADD COLUMN status TEXT NOT NULL DEFAULT 'canary'")
        if "canary_target" not in ad_cols:
            conn.execute("ALTER TABLE adapter_registry ADD COLUMN canary_target INTEGER NOT NULL DEFAULT 3")
        if "success_count" not in ad_cols:
            conn.execute("ALTER TABLE adapter_registry ADD COLUMN success_count INTEGER NOT NULL DEFAULT 0")
        if "failure_count" not in ad_cols:
            conn.execute("ALTER TABLE adapter_registry ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0")
        if "last_used_at" not in ad_cols:
            conn.execute("ALTER TABLE adapter_registry ADD COLUMN last_used_at TEXT")
        conn.commit()


def enqueue_dlq(
    source: str,
    payload: Any,
    error_message: str,
    db_path: str = DB_PATH,
) -> str:
    """Save an invalid payload and its error message to the DLQ table.

    Args:
        source: Webhook source identifier (e.g. 'shopify', 'stripe').
        payload: The raw failed payload (dict or raw string).
        error_message: Detailed Pydantic validation error or JSON decode failure.
        db_path: Target SQLite database file.

    Returns:
        The generated DLQ record ID (UUID).
    """
    dlq_id = str(uuid.uuid4())
    now = _get_utc_now()
    payload_str = payload if isinstance(payload, str) else json.dumps(payload)

    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO dead_letter_queue (
                id, source, payload, error_message, status, retry_count,
                adapter_code, confidence_score, reasoning_trace, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'pending', 0, NULL, NULL, NULL, ?, ?)
            """,
            (dlq_id, source, payload_str, error_message, now, now),
        )
        conn.commit()

    return dlq_id


def get_dlq_item(item_id: str, db_path: str = DB_PATH) -> Optional[dict[str, Any]]:
    """Retrieve a single DLQ record by ID."""
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            "SELECT * FROM dead_letter_queue WHERE id = ?",
            (item_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def list_dlq_items(
    status: Optional[str] = None,
    limit: int = 50,
    db_path: str = DB_PATH,
) -> list[dict[str, Any]]:
    """List DLQ records, optionally filtered by status (e.g. 'pending')."""
    with get_db_connection(db_path) as conn:
        if status:
            cursor = conn.execute(
                "SELECT * FROM dead_letter_queue WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            cursor = conn.execute(
                "SELECT * FROM dead_letter_queue ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        return [dict(row) for row in cursor.fetchall()]


def update_dlq_status(
    item_id: str,
    status: str,
    retry_count: Optional[int] = None,
    adapter_code: Optional[str] = None,
    confidence_score: Optional[float] = None,
    reasoning_trace: Optional[Any] = None,
    db_path: str = DB_PATH,
) -> bool:
    """Update status, retry count, adapter code, confidence, and reasoning trace of a DLQ entry."""
    now = _get_utc_now()
    updates = ["status = ?", "updated_at = ?"]
    params: list[Any] = [status, now]

    if retry_count is not None:
        updates.append("retry_count = ?")
        params.append(retry_count)

    if adapter_code is not None:
        updates.append("adapter_code = ?")
        params.append(adapter_code)

    if confidence_score is not None:
        updates.append("confidence_score = ?")
        params.append(confidence_score)

    if reasoning_trace is not None:
        trace_str = reasoning_trace if isinstance(reasoning_trace, str) else json.dumps(reasoning_trace)
        updates.append("reasoning_trace = ?")
        params.append(trace_str)

    params.append(item_id)
    query = f"UPDATE dead_letter_queue SET {', '.join(updates)} WHERE id = ?"

    with get_db_connection(db_path) as conn:
        cursor = conn.execute(query, params)
        conn.commit()
        return cursor.rowcount > 0


def clear_dlq(db_path: str = DB_PATH) -> None:
    """Clear all records from DLQ table (useful for test teardown)."""
    with get_db_connection(db_path) as conn:
        conn.execute("DELETE FROM dead_letter_queue")
        conn.commit()


def save_persistent_adapter(
    source: str,
    adapter_code: str,
    confidence_score: float,
    status: str = "canary",
    canary_target: int = 3,
    metadata: Optional[dict[str, Any]] = None,
    db_path: str = DB_PATH,
) -> bool:
    """Persist or update an approved adapter in the SQLite adapter_registry table."""
    now = _get_utc_now()
    meta_json = json.dumps(metadata or {})
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO adapter_registry (
                source, adapter_code, confidence_score, status, canary_target,
                success_count, failure_count, metadata, created_at, updated_at, last_used_at
            )
            VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, NULL)
            ON CONFLICT(source) DO UPDATE SET
                adapter_code = excluded.adapter_code,
                confidence_score = excluded.confidence_score,
                status = excluded.status,
                canary_target = excluded.canary_target,
                success_count = 0,
                failure_count = 0,
                metadata = excluded.metadata,
                updated_at = excluded.updated_at
            """,
            (source.lower().strip(), adapter_code, confidence_score, status, canary_target, meta_json, now, now),
        )
        conn.commit()
        return True


def record_persistent_adapter_outcome(
    source: str,
    success: bool,
    db_path: str = DB_PATH,
) -> dict[str, Any]:
    """Record an execution outcome for a cached adapter, driving Canary promotion or Circuit Breaker."""
    now = _get_utc_now()
    key = source.lower().strip()
    with get_db_connection(db_path) as conn:
        cursor = conn.execute("SELECT * FROM adapter_registry WHERE source = ?", (key,))
        row = cursor.fetchone()
        if not row:
            return {}

        current = dict(row)
        new_status = current.get("status", "canary")
        success_count = current.get("success_count", 0)
        failure_count = current.get("failure_count", 0)
        canary_target = current.get("canary_target", 3)

        if success:
            success_count += 1
            # Automatic Canary Promotion to Active once target consecutive successes achieved
            if new_status == "canary" and success_count >= canary_target:
                new_status = "active"
        else:
            failure_count += 1
            # Trip Circuit Breaker: degrade adapter so gateway falls back safely to DLQ quarantine
            new_status = "degraded"

        conn.execute(
            """
            UPDATE adapter_registry
            SET status = ?, success_count = ?, failure_count = ?, updated_at = ?, last_used_at = ?
            WHERE source = ?
            """,
            (new_status, success_count, failure_count, now, now, key),
        )
        conn.commit()

        current["status"] = new_status
        current["success_count"] = success_count
        current["failure_count"] = failure_count
        current["last_used_at"] = now
        return current


def get_persistent_adapter(source: str, db_path: str = DB_PATH) -> Optional[dict[str, Any]]:
    """Retrieve a persistent adapter by source name from SQLite."""
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            "SELECT * FROM adapter_registry WHERE source = ?",
            (source.lower().strip(),),
        )
        row = cursor.fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("metadata"):
            try:
                d["metadata"] = json.loads(d["metadata"])
            except Exception:
                d["metadata"] = {}
        return d


def list_persistent_adapters(db_path: str = DB_PATH) -> list[dict[str, Any]]:
    """List all persistent adapters from SQLite."""
    with get_db_connection(db_path) as conn:
        cursor = conn.execute("SELECT * FROM adapter_registry ORDER BY updated_at DESC")
        rows = []
        for r in cursor.fetchall():
            d = dict(r)
            if d.get("metadata"):
                try:
                    d["metadata"] = json.loads(d["metadata"])
                except Exception:
                    d["metadata"] = {}
            rows.append(d)
        return rows


def remove_persistent_adapter(source: str, db_path: str = DB_PATH) -> bool:
    """Delete a persistent adapter from SQLite."""
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            "DELETE FROM adapter_registry WHERE source = ?",
            (source.lower().strip(),),
        )
        conn.commit()
        return cursor.rowcount > 0


def clear_persistent_adapters(db_path: str = DB_PATH) -> None:
    """Clear all records from adapter_registry table."""
    with get_db_connection(db_path) as conn:
        conn.execute("DELETE FROM adapter_registry")
        conn.commit()
