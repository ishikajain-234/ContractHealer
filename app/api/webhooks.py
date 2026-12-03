import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.core.adapter_registry import get_adapter, list_adapters, record_adapter_outcome
from app.core.registry import get_model_for_source, get_secret_for_source
from app.core.security import verify_hmac_signature
from app.db.dlq import enqueue_dlq, get_dlq_item, list_dlq_items
from app.sandbox.executor import execute_adapter_in_sandbox, validate_adapted_payload
from app.services.alerting import clear_alerts, list_alerts
from app.services.healer_service import heal_dlq_item, heal_pending_dlq_items

logger = logging.getLogger("contract_healer.webhooks")
router = APIRouter(prefix="/api/v1", tags=["webhooks"])


@router.post("/webhooks/{source_name}", status_code=status.HTTP_200_OK)
async def receive_webhook(
    source_name: str,
    request: Request,
    x_signature_256: Optional[str] = Header(None, alias="X-Signature-256"),
    x_hub_signature_256: Optional[str] = Header(None, alias="X-Hub-Signature-256"),
) -> JSONResponse:
    """Receive, verify HMAC, and validate third-party incoming webhooks.

    If schema drift / validation failure occurs:
    1. First checks if an active adapter is already cached in memory.
       If cached adapter successfully heals the payload, accepts immediately (200 OK).
    2. Otherwise, safely quarantines payload into the SQLite DLQ with status 'pending'
       and returns HTTP 202.
    """
    normalized_source = source_name.lower().strip()
    model_cls = get_model_for_source(normalized_source)

    if model_cls is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown webhook source '{source_name}'. Registered sources: shopify, stripe.",
        )

    # 1. Read raw body bytes for HMAC verification
    raw_body = await request.body()
    signature = x_signature_256 or x_hub_signature_256
    secret = get_secret_for_source(normalized_source)

    if not verify_hmac_signature(raw_body, signature, secret):
        logger.warning(
            "HMAC signature verification failed for source=%s", normalized_source
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing HMAC signature header (X-Signature-256)",
        )

    # 2. Parse JSON payload
    try:
        payload_data: Any = json.loads(raw_body.decode("utf-8"))
    except Exception as parse_exc:
        error_msg = f"Malformed JSON: {str(parse_exc)}"
        logger.error("Failed to parse JSON for source=%s: %s", normalized_source, error_msg)
        dlq_id = enqueue_dlq(
            source=normalized_source,
            payload=raw_body.decode("utf-8", errors="replace"),
            error_message=error_msg,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "status": "quarantined",
                "dlq_id": dlq_id,
                "source": normalized_source,
                "message": "Malformed JSON payload stored in Dead-Letter Queue",
                "errors": [{"loc": ["body"], "msg": error_msg, "type": "value_error.json"}],
            },
        )

    # 3. Validate against standard Pydantic v2 model
    try:
        validated_instance = model_cls.model_validate(payload_data)
        logger.info(
            "Webhook validated successfully for source=%s", normalized_source
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "accepted",
                "source": normalized_source,
                "auto_adapted": False,
                "message": "Payload validated successfully against expected schema",
                "data": validated_instance.model_dump(),
            },
        )
    except ValidationError as val_err:
        # Schema drift detected! Check if an adapter is already cached in memory.
        topic = (
            request.headers.get("X-Shopify-Topic")
            or request.headers.get("Stripe-Event-Type")
            or request.headers.get("X-Event-Type")
            or (payload_data.get("event_type") if isinstance(payload_data, dict) else None)
            or (payload_data.get("type") if isinstance(payload_data, dict) else None)
        )
        cached_adapter = get_adapter(normalized_source, topic=topic, payload=payload_data)
        if cached_adapter and "adapter_code" in cached_adapter:
            logger.info(
                "Attempting real-time healing using cached adapter for source=%s (topic=%s)...",
                normalized_source,
                topic,
            )
            sandbox_res = execute_adapter_in_sandbox(
                cached_adapter["adapter_code"],
                payload_data,
                timeout_seconds=2.0,
            )
            if sandbox_res.success and sandbox_res.output_payload:
                is_valid, validated_obj, _ = validate_adapted_payload(
                    sandbox_res.output_payload, model_cls
                )
                if is_valid and validated_obj:
                    # Record success towards Canary Promotion
                    record_adapter_outcome(normalized_source, success=True, topic=topic)
                    logger.info(
                        "Payload successfully adapted and validated via cached adapter for source=%s",
                        normalized_source,
                    )
                    return JSONResponse(
                        status_code=status.HTTP_200_OK,
                        content={
                            "status": "accepted",
                            "source": normalized_source,
                            "topic": topic,
                            "auto_adapted": True,
                            "message": "Payload adapted via cached schema-drift adapter and validated",
                            "data": validated_obj.model_dump(),
                        },
                    )
                else:
                    # Adapter failed validation on live traffic: trip circuit breaker
                    record_adapter_outcome(normalized_source, success=False, topic=topic)
            else:
                record_adapter_outcome(normalized_source, success=False, topic=topic)

        # No working adapter cached or cached adapter did not fix new drift: Quarantined to DLQ
        error_details = val_err.errors()
        error_summary = str(val_err)
        logger.warning(
            "Schema drift / validation failure for source=%s. Enqueueing into DLQ.",
            normalized_source,
        )

        dlq_id = enqueue_dlq(
            source=normalized_source,
            payload=payload_data,
            error_message=error_summary,
        )

        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "status": "quarantined",
                "dlq_id": dlq_id,
                "source": normalized_source,
                "message": "Schema drift detected. Payload quarantined into DLQ for autonomous healing.",
                "errors": [
                    {
                        "loc": list(err.get("loc", [])),
                        "msg": err.get("msg"),
                        "type": err.get("type"),
                    }
                    for err in error_details
                ],
            },
        )


@router.get("/dlq", status_code=status.HTTP_200_OK)
def list_dlq(status_filter: Optional[str] = None, limit: int = 50) -> dict[str, Any]:
    """Inspect Dead-Letter Queue items."""
    items = list_dlq_items(status=status_filter, limit=limit)
    return {
        "count": len(items),
        "items": items,
    }


@router.get("/dlq/{item_id}", status_code=status.HTTP_200_OK)
def get_dlq(item_id: str) -> dict[str, Any]:
    """Inspect a specific Dead-Letter Queue item by ID."""
    item = get_dlq_item(item_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DLQ item not found")
    return item


@router.post("/dlq/{dlq_id}/heal", status_code=status.HTTP_200_OK)
def trigger_heal_dlq(dlq_id: str) -> dict[str, Any]:
    """Manually trigger autonomous healing for a specific DLQ item."""
    result = heal_dlq_item(dlq_id)
    if result.get("status") == "not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=result.get("message", f"DLQ item '{dlq_id}' not found"),
        )
    return result


@router.post("/dlq/heal-pending", status_code=status.HTTP_200_OK)
def trigger_heal_pending_dlq(limit: int = Query(10, ge=1, le=100)) -> dict[str, Any]:
    """Trigger autonomous healing for all pending DLQ items (up to batch limit)."""
    return heal_pending_dlq_items(batch_size=limit)


@router.get("/adapters", status_code=status.HTTP_200_OK)
def get_cached_adapters() -> dict[str, Any]:
    """List currently cached schema adapters in the in-memory registry."""
    adapters = list_adapters()
    return {
        "count": len(adapters),
        "adapters": adapters,
    }


@router.get("/alerts", status_code=status.HTTP_200_OK)
def get_incident_alerts(
    limit: int = Query(50, ge=1, le=200),
    source: Optional[str] = None,
) -> dict[str, Any]:
    """Inspect recent operational incident alerts (human-in-the-loop triggers, circuit breakers)."""
    alerts = list_alerts(limit=limit, source_filter=source)
    return {
        "count": len(alerts),
        "alerts": alerts,
    }


@router.delete("/alerts", status_code=status.HTTP_200_OK)
def delete_alerts() -> dict[str, str]:
    """Clear alert audit log (for testing / admin maintenance)."""
    clear_alerts()
    return {"status": "ok", "message": "Alert audit log cleared"}
