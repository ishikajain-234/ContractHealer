from typing import Any, Optional, TypedDict


class AgentState(TypedDict, total=False):
    """LangGraph state schema for ContractHealer Schema-Drift Adapter agent."""

    source_name: str
    raw_payload: dict[str, Any]
    pydantic_error: str
    target_model_name: str
    target_schema: dict[str, Any]

    # Node outputs
    perceptions: str
    structured_perceptions: dict[str, Any]
    transformation_plan: str
    structured_plan: list[dict[str, Any]]
    adapter_code: str

    # Sandbox, Reflection & Observability
    adapted_payload: Optional[dict[str, Any]]
    validation_success: bool
    current_error: Optional[str]
    retry_count: int
    max_retries: int
    confidence_score: float
    status: str  # "in_progress", "retrying", "success", "needs_human_review"
    execution_logs: list[str]
    attempt_history: list[dict[str, Any]]
    reasoning_trace: dict[str, Any]
