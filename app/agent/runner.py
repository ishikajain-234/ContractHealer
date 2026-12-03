import logging
from typing import Any, Optional

from app.agent.graph import healing_graph
from app.agent.state import AgentState
from app.core.registry import get_model_for_source

logger = logging.getLogger("contract_healer.agent.runner")


def run_healing_agent(
    source_name: str,
    payload: dict[str, Any],
    error_message: str,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Execute the ContractHealer autonomous schema-drift adapter agent.

    Args:
        source_name: The webhook source identifier (e.g. 'shopify', 'stripe').
        payload: The failed incoming raw JSON dictionary.
        error_message: String detailing the Pydantic validation failure.
        max_retries: Maximum self-correction attempts before marking for human review.

    Returns:
        Dictionary containing agent status ('success' or 'needs_human_review'),
        generated adapter code, healed payload, confidence score, and execution logs.
    """
    model_cls = get_model_for_source(source_name)
    if not model_cls:
        raise ValueError(
            f"No registered Pydantic model for webhook source '{source_name}'. "
            f"Available: shopify, stripe."
        )

    target_schema = model_cls.model_json_schema()

    initial_state: AgentState = {
        "source_name": source_name,
        "raw_payload": payload,
        "pydantic_error": error_message,
        "target_model_name": model_cls.__name__,
        "target_schema": target_schema,
        "perceptions": "",
        "transformation_plan": "",
        "adapter_code": "",
        "adapted_payload": None,
        "validation_success": False,
        "current_error": None,
        "retry_count": 0,
        "max_retries": max_retries,
        "confidence_score": 0.0,
        "status": "in_progress",
        "execution_logs": [],
    }

    logger.info(
        "Initiating LangGraph Schema-Drift Agent for source '%s' with model '%s'",
        source_name,
        model_cls.__name__,
    )

    final_state = healing_graph.invoke(initial_state)

    logger.info(
        "Agent finished with status: '%s' (Confidence: %s, Retries: %d)",
        final_state.get("status"),
        final_state.get("confidence_score"),
        final_state.get("retry_count", 0),
    )

    return {
        "status": final_state.get("status"),
        "source": source_name,
        "adapter_code": final_state.get("adapter_code"),
        "adapted_payload": final_state.get("adapted_payload"),
        "confidence_score": final_state.get("confidence_score", 0.0),
        "retry_count": final_state.get("retry_count", 0),
        "validation_success": final_state.get("validation_success", False),
        "error": final_state.get("current_error"),
        "execution_logs": final_state.get("execution_logs", []),
        "reasoning_trace": final_state.get("reasoning_trace", {}),
    }
