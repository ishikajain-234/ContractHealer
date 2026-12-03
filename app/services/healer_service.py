import json
import logging
from typing import Any, Optional

from app.agent.runner import run_healing_agent
from app.core.adapter_registry import get_adapter, register_adapter
from app.core.registry import get_model_for_source
from app.db.dlq import get_dlq_item, list_dlq_items, update_dlq_status
from app.sandbox.executor import execute_adapter_in_sandbox, validate_adapted_payload
from app.services.alerting import dispatch_alert

logger = logging.getLogger("contract_healer.services.healer")


def process_and_dispatch_payload(
    source_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Execute normal downstream processing and validation for a webhook payload.

    In production, this would dispatch events to databases, order fulfillment,
    billing workers, etc. For ContractHealer, it validates against the strict
    contract and confirms the payload is clean and accepted.
    """
    model_cls = get_model_for_source(source_name)
    if not model_cls:
        raise ValueError(f"Unknown source '{source_name}' during replay dispatch.")

    is_valid, validated_obj, err = validate_adapted_payload(payload, model_cls)
    if not is_valid or validated_obj is None:
        raise ValueError(f"Replay validation failed: {err}")

    logger.info(
        "[REPLAY] Payload reprocessed successfully for source '%s'. Downstream dispatch simulated.",
        source_name,
    )
    return {
        "dispatched": True,
        "source": source_name,
        "data": validated_obj.model_dump(),
    }


def heal_dlq_item(dlq_id: str) -> dict[str, Any]:
    """Retrieve a single DLQ item, invoke the LangGraph agent, and handle replay & state update.

    Args:
        dlq_id: The UUID of the quarantined Dead-Letter Queue record.

    Returns:
        Structured response with healing outcome, replay result, and adapter metadata.
    """
    item = get_dlq_item(dlq_id)
    if not item:
        logger.warning("[HEALER] DLQ item '%s' not found.", dlq_id)
        return {"status": "not_found", "message": f"DLQ record '{dlq_id}' does not exist."}

    source = item["source"]
    current_status = item["status"]

    if current_status == "resolved":
        logger.info("[HEALER] DLQ item '%s' is already resolved.", dlq_id)
        return {
            "status": "already_resolved",
            "dlq_id": dlq_id,
            "source": source,
            "message": "Item was previously resolved.",
        }

    # Parse raw payload
    try:
        raw_payload = json.loads(item["payload"]) if isinstance(item["payload"], str) else item["payload"]
    except Exception as exc:
        raw_payload = {"raw_unparsed": str(item["payload"])}

    error_msg = item["error_message"]

    logger.info(
        "[HEALER] Initiating autonomous healing for DLQ item '%s' (source='%s')...",
        dlq_id,
        source,
    )

    # Mark as in-flight healing
    update_dlq_status(dlq_id, status="healing")

    # Run LangGraph healing agent with error boundary
    try:
        agent_result = run_healing_agent(
            source_name=source,
            payload=raw_payload,
            error_message=error_msg,
            max_retries=3,
        )
    except Exception as agent_exc:
        logger.exception(
            "[HEALER] Unexpected agent error while healing DLQ item '%s': %s",
            dlq_id,
            agent_exc,
        )
        update_dlq_status(
            item_id=dlq_id,
            status="needs_human_review",
            retry_count=3,
        )
        dispatch_alert(
            event_type="needs_human_review",
            source=source,
            message=f"Fatal agent exception during autonomous healing: {agent_exc}",
            severity="CRITICAL",
            item_id=dlq_id,
            metadata={"error": str(agent_exc)},
        )
        return {
            "status": "needs_human_review",
            "dlq_id": dlq_id,
            "source": source,
            "replayed": False,
            "confidence_score": 0.0,
            "retry_count": 3,
            "error": f"Agent execution exception: {agent_exc}",
            "execution_logs": [f"Fatal agent exception: {agent_exc}"],
        }

    if agent_result["status"] == "success":
        adapter_code = agent_result["adapter_code"]
        confidence = agent_result["confidence_score"]
        adapted_payload = agent_result["adapted_payload"]
        retry_count = agent_result["retry_count"]

        # 1. Register adapter in in-memory registry
        register_adapter(
            source_name=source,
            adapter_code=adapter_code,
            confidence_score=confidence,
            metadata={"origin_dlq_id": dlq_id},
        )

        # 2. Replay the healed payload through normal processing path
        try:
            replay_result = process_and_dispatch_payload(source, adapted_payload)
            replay_success = True
            replay_error = None
        except Exception as replay_exc:
            logger.error("[REPLAY] Replay processing error: %s", replay_exc)
            replay_success = False
            replay_error = str(replay_exc)

        # 3. Update DLQ status in SQLite
        update_dlq_status(
            item_id=dlq_id,
            status="resolved",
            retry_count=retry_count,
            adapter_code=adapter_code,
            confidence_score=confidence,
            reasoning_trace=agent_result.get("reasoning_trace"),
        )

        logger.info(
            "[HEALER] DLQ item '%s' healed and RESOLVED! Replay success=%s (Confidence=%.2f)",
            dlq_id,
            replay_success,
            confidence,
        )

        return {
            "status": "resolved",
            "dlq_id": dlq_id,
            "source": source,
            "replayed": replay_success,
            "replay_error": replay_error,
            "healed_payload": adapted_payload,
            "confidence_score": confidence,
            "retry_count": retry_count,
            "adapter_code": adapter_code,
            "execution_logs": agent_result["execution_logs"],
            "reasoning_trace": agent_result.get("reasoning_trace", {}),
        }

    else:
        # Mark as needs_human_review
        retry_count = agent_result.get("retry_count", 3)
        update_dlq_status(
            item_id=dlq_id,
            status="needs_human_review",
            retry_count=retry_count,
            confidence_score=0.0,
            reasoning_trace=agent_result.get("reasoning_trace"),
        )

        logger.warning(
            "[HEALER] DLQ item '%s' could not be resolved automatically. Marked 'needs_human_review'.",
            dlq_id,
        )

        dispatch_alert(
            event_type="needs_human_review",
            source=source,
            message=f"Autonomous healing exhausted retries or encountered irrecoverable drift: {agent_result.get('error', 'Schema validation failed')}",
            severity="CRITICAL",
            item_id=dlq_id,
            metadata={
                "retry_count": retry_count,
                "error": agent_result.get("error"),
                "source": source,
            },
        )

        return {
            "status": "needs_human_review",
            "dlq_id": dlq_id,
            "source": source,
            "replayed": False,
            "confidence_score": 0.0,
            "retry_count": retry_count,
            "error": agent_result.get("error"),
            "execution_logs": agent_result.get("execution_logs", []),
            "reasoning_trace": agent_result.get("reasoning_trace", {}),
        }


def heal_pending_dlq_items(batch_size: int = 10) -> dict[str, Any]:
    """Retrieve a batch of pending DLQ items and execute healing sequentially.

    Args:
        batch_size: Maximum number of items to process (default 10).

    Returns:
        Summary metrics and list of item results.
    """
    pending_items = list_dlq_items(status="pending", limit=batch_size)
    total = len(pending_items)

    logger.info("[BATCH HEALER] Processing %d pending DLQ items...", total)

    results = []
    resolved_count = 0
    needs_review_count = 0

    for item in pending_items:
        res = heal_dlq_item(item["id"])
        results.append(res)
        if res.get("status") == "resolved":
            resolved_count += 1
        elif res.get("status") == "needs_human_review":
            needs_review_count += 1

    logger.info(
        "[BATCH HEALER] Finished batch. Total: %d, Resolved: %d, Needs Human Review: %d",
        total,
        resolved_count,
        needs_review_count,
    )

    return {
        "total_processed": total,
        "resolved_count": resolved_count,
        "needs_human_review_count": needs_review_count,
        "items": results,
    }
