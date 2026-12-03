from datetime import datetime, timezone
import hashlib
import logging
from typing import Any, Optional

from app.db.dlq import (
    clear_persistent_adapters,
    get_persistent_adapter,
    list_persistent_adapters,
    record_persistent_adapter_outcome,
    remove_persistent_adapter,
    save_persistent_adapter,
)
from app.core.alerting import dispatch_alert

logger = logging.getLogger("contract_healer.adapter_registry")

# In-memory dictionary cache: compound_key -> adapter metadata
_ADAPTER_REGISTRY: dict[str, dict[str, Any]] = {}


def _get_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_payload_signature(payload: Any) -> str:
    """Compute a deterministic structural fingerprint based on dictionary key tree and types.
    
    This fingerprint isolates different schema mutation shapes for the same vendor,
    preventing adapter collisions when multiple distinct drifts occur.
    """
    def _extract_keys(val: Any) -> Any:
        if isinstance(val, dict):
            return sorted([(k, _extract_keys(v)) for k, v in val.items()])
        elif isinstance(val, list):
            return [_extract_keys(val[0])] if val else []
        return type(val).__name__

    try:
        structure = _extract_keys(payload)
        raw_str = str(structure)
        return hashlib.sha256(raw_str.encode("utf-8")).hexdigest()[:12]
    except Exception:
        return "unknown_sig"


def build_adapter_key(
    source_name: str,
    topic: Optional[str] = None,
    signature: Optional[str] = None,
) -> str:
    """Construct compound adapter registry key.
    
    Priority hierarchy:
    1. source:topic (e.g., 'shopify:orders/create')
    2. source#signature (e.g., 'shopify#a1b2c3d4e5f6')
    3. source (e.g., 'shopify')
    """
    key = source_name.lower().strip()
    if topic:
        return f"{key}:{topic.lower().strip()}"
    if signature:
        return f"{key}#{signature.lower().strip()}"
    return key


def register_adapter(
    source_name: str,
    adapter_code: str,
    confidence_score: float,
    metadata: Optional[dict[str, Any]] = None,
    canary_target: int = 3,
    topic: Optional[str] = None,
    signature: Optional[str] = None,
) -> dict[str, Any]:
    """Store or update a verified adapter in memory and SQLite persistent storage.

    Supports optional topic (e.g. 'orders/create') or structural payload fingerprint
    to prevent cross-event or cross-drift collisions.

    New adapters start in 'canary' mode and automatically promote to 'active' once
    canary_target consecutive live requests are successfully validated.
    """
    key = build_adapter_key(source_name, topic=topic, signature=signature)
    record = {
        "source": key,
        "base_source": source_name.lower().strip(),
        "topic": topic,
        "signature": signature,
        "adapter_code": adapter_code,
        "confidence_score": confidence_score,
        "status": "canary",
        "canary_target": canary_target,
        "success_count": 0,
        "failure_count": 0,
        "created_at": _get_utc_now(),
        "metadata": metadata or {},
    }
    _ADAPTER_REGISTRY[key] = record

    try:
        save_persistent_adapter(
            source=key,
            adapter_code=adapter_code,
            confidence_score=confidence_score,
            status="canary",
            canary_target=canary_target,
            metadata=metadata,
        )
    except Exception as exc:
        logger.warning("Could not persist adapter to SQLite: %s", exc)

    logger.info(
        "Registered canary adapter for key '%s' (target=%d) with confidence %.2f in registry",
        key,
        canary_target,
        confidence_score,
    )
    return record


def _lookup_record(key: str) -> Optional[dict[str, Any]]:
    """Helper to fetch from memory or persistent DB and check circuit breaker."""
    record = _ADAPTER_REGISTRY.get(key)
    if not record:
        try:
            persistent = get_persistent_adapter(key)
            if persistent:
                record = persistent
                _ADAPTER_REGISTRY[key] = persistent
        except Exception as exc:
            logger.warning("Error fetching persistent adapter from SQLite: %s", exc)

    if record and record.get("status") == "degraded":
        logger.warning("Circuit Breaker Active: Adapter for '%s' is degraded.", key)
        return None
    return record


def get_adapter(
    source_name: str,
    topic: Optional[str] = None,
    signature: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Retrieve the cached adapter using hierarchical fallback resolution.
    
    Resolution order:
    1. Topic-specific adapter (source:topic)
    2. Signature-specific adapter (source#signature)
    3. Global source adapter (source)
    """
    norm_source = source_name.lower().strip()

    # 1. Topic-specific lookup
    if topic:
        topic_key = build_adapter_key(norm_source, topic=topic)
        rec = _lookup_record(topic_key)
        if rec:
            return rec

    # 2. Structural signature lookup
    sig = signature
    if not sig and payload is not None:
        sig = compute_payload_signature(payload)
    if sig:
        sig_key = build_adapter_key(norm_source, signature=sig)
        rec = _lookup_record(sig_key)
        if rec:
            return rec

    # 3. Base source fallback
    return _lookup_record(norm_source)


def record_adapter_outcome(
    source_name: str,
    success: bool,
    topic: Optional[str] = None,
    signature: Optional[str] = None,
) -> dict[str, Any]:
    """Record live execution outcome, driving Canary promotion or Circuit Breaker degradation.
    
    Automatically dispatches alerts on circuit breaker trips or canary promotions.
    """
    key = build_adapter_key(source_name, topic=topic, signature=signature)
    # Check if this exact key is registered; if not and topic/sig provided, try base source
    if key not in _ADAPTER_REGISTRY and (topic or signature):
        base_key = source_name.lower().strip()
        if base_key in _ADAPTER_REGISTRY:
            key = base_key

    try:
        updated = record_persistent_adapter_outcome(key, success)
        if updated:
            if updated.get("status") == "degraded":
                logger.error("CIRCUIT BREAKER TRIPPED for key '%s'. Adapter marked degraded.", key)
                if key in _ADAPTER_REGISTRY:
                    _ADAPTER_REGISTRY[key]["status"] = "degraded"
                dispatch_alert(
                    event_type="circuit_breaker_tripped",
                    source=key,
                    message=f"Adapter for key '{key}' failed live webhook validation. Circuit breaker tripped to DEGRADED.",
                    severity="CRITICAL",
                )
            elif updated.get("status") == "active" and key in _ADAPTER_REGISTRY:
                _ADAPTER_REGISTRY[key]["status"] = "active"
                logger.info("CANARY PROMOTION: Adapter for '%s' promoted to ACTIVE status!", key)
                dispatch_alert(
                    event_type="adapter_promoted",
                    source=key,
                    message=f"Adapter for key '{key}' successfully promoted to ACTIVE status after passing live canary testing.",
                    severity="INFO",
                )
            if key in _ADAPTER_REGISTRY:
                _ADAPTER_REGISTRY[key]["success_count"] = updated.get("success_count", 0)
                _ADAPTER_REGISTRY[key]["failure_count"] = updated.get("failure_count", 0)
            return updated
    except Exception as exc:
        logger.warning("Failed to record adapter outcome: %s", exc)
    return {}



def list_adapters() -> list[dict[str, Any]]:
    """Return all currently cached adapters, syncing from persistent SQLite store."""
    try:
        persistent_list = list_persistent_adapters()
        for p in persistent_list:
            if p["source"] not in _ADAPTER_REGISTRY:
                _ADAPTER_REGISTRY[p["source"]] = p
    except Exception:
        pass
    return list(_ADAPTER_REGISTRY.values())


def remove_adapter(source_name: str) -> bool:
    """Remove an adapter from both in-memory cache and persistent store."""
    key = source_name.lower().strip()
    removed_mem = False
    if key in _ADAPTER_REGISTRY:
        del _ADAPTER_REGISTRY[key]
        removed_mem = True
    try:
        removed_db = remove_persistent_adapter(key)
    except Exception:
        removed_db = False
    return removed_mem or removed_db


def clear_adapters(clear_db: bool = True) -> None:
    """Clear cached adapters from memory and optionally SQLite (for test resets)."""
    _ADAPTER_REGISTRY.clear()
    if clear_db:
        try:
            clear_persistent_adapters()
        except Exception:
            pass
    logger.info("Cleared in-memory and persistent adapter registry")
