import pytest
from app.agent.nodes import act_node, perceive_node, reflect_node, sandbox_node
from app.agent.runner import run_healing_agent
from app.agent.schema_analyzer import (
    analyze_schema_drift,
    build_actionable_plan,
    synthesize_code_from_plan,
)
from app.core.adapter_registry import (
    clear_adapters,
    get_adapter,
    list_adapters,
    register_adapter,
    remove_adapter,
)
from app.db.dlq import (
    clear_persistent_adapters,
    get_persistent_adapter,
    init_db,
    list_persistent_adapters,
)
from app.models.shopify import ShopifyCustomerPayload
from app.models.stripe import StripePaymentEvent


@pytest.fixture(autouse=True)
def setup_teardown():
    init_db()
    clear_adapters()
    yield
    clear_adapters()


def test_early_exit_on_irrecoverable_drift():
    """Verify that when required fields are completely absent, the agent flags it immediately."""
    raw_payload = {"arbitrary_data": "unknown"}
    schema = ShopifyCustomerPayload.model_json_schema()
    
    # 1. Perception check
    diff = analyze_schema_drift(raw_payload, schema, "Field required")
    assert diff["is_irrecoverable"] is True
    assert "email" in diff["missing_required"]
    assert "first_name" in diff["missing_required"]

    # 2. Agent run check - should immediately mark needs_human_review with 0.0 confidence
    res = run_healing_agent(
        source_name="shopify",
        payload=raw_payload,
        error_message="Field required for customer_id, email",
        max_retries=3,
    )
    assert res["status"] == "needs_human_review"
    assert res["confidence_score"] == 0.0
    assert res["reasoning_trace"]["is_irrecoverable"] is True
    assert "Irrecoverable drift" in res["reasoning_trace"]["confidence_breakdown"]["rationale"]


def test_dynamic_code_synthesis_from_plan():
    """Verify that synthesize_code_from_plan produces working Python code directly from plan directives."""
    raw_payload = {
        "user_identifier": "usr_99112",
        "email": "test@domain.com",
        "first_name": "John",
        "last_name": "Doe",
        "total_orders": "15",
    }
    schema = ShopifyCustomerPayload.model_json_schema()
    diff = analyze_schema_drift(raw_payload, schema, "Validation error")
    plan, _ = build_actionable_plan(diff, schema)
    
    code = synthesize_code_from_plan("shopify", raw_payload, schema, plan)
    assert "def adapt_payload(data: dict) -> dict:" in code
    assert "user_identifier" in code or "customer_id" in code
    
    # Execute code in a fresh namespace
    ns = {}
    exec(code, ns)
    adapted = ns["adapt_payload"](raw_payload)
    assert adapted["customer_id"] == "usr_99112"
    assert adapted["total_orders"] == 15
    assert adapted["email"] == "test@domain.com"


def test_regression_safety_verification():
    """Verify that sandbox execution checks for regressions against baseline valid payload."""
    raw_drifted = {
        "user_identifier": "usr_123",
        "email": "sarah@example.com",
        "first_name": "Sarah",
        "last_name": "Connor",
    }
    res = run_healing_agent(
        source_name="shopify",
        payload=raw_drifted,
        error_message="Field required: customer_id",
        max_retries=3,
    )
    assert res["status"] == "success"
    assert res["confidence_score"] >= 0.95
    assert res["reasoning_trace"]["regression_safety_verified"] is True


def test_persistent_sqlite_adapter_registry():
    """Verify that cached adapters persist to SQLite and sync back into memory."""
    source = "test_shopify_provider"
    adapter_code = "def adapt_payload(d): return d"
    confidence = 0.97
    
    # Register adapter
    record = register_adapter(source, adapter_code, confidence, metadata={"test": True})
    assert record["source"] == source
    
    # Check SQLite direct table
    db_record = get_persistent_adapter(source)
    assert db_record is not None
    assert db_record["adapter_code"] == adapter_code
    assert db_record["confidence_score"] == confidence
    assert db_record["metadata"] == {"test": True}
    
    # Clear in-memory cache ONLY, verify retrieval pulls from SQLite
    clear_adapters(clear_db=False)
    cached_again = get_adapter(source)
    assert cached_again is not None
    assert cached_again["source"] == source
    assert cached_again["confidence_score"] == confidence
    
    # Remove adapter
    remove_adapter(source)
    assert get_adapter(source) is None
    assert get_persistent_adapter(source) is None


def test_stripe_missing_required_data_not_fabricated():
    """Verify Stripe payload missing the entire 'data' object escalates to needs_human_review."""
    incomplete_stripe = {
        "event_id": "evt_missing_data",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730370000,
    }
    res = run_healing_agent(
        source_name="stripe",
        payload=incomplete_stripe,
        error_message="Field required: data",
        max_retries=3,
    )
    assert res["status"] == "needs_human_review"
    assert res["confidence_score"] == 0.0
    assert res["reasoning_trace"]["is_irrecoverable"] is True
