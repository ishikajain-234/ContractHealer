from pathlib import Path
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pytest
from app.agent.nodes import act_node, perceive_node, plan_node, reflect_node, sandbox_node
from app.agent.runner import run_healing_agent
from app.agent.state import AgentState
from app.models.shopify import ShopifyCustomerPayload
from app.sandbox.executor import execute_adapter_in_sandbox, validate_adapted_payload


def test_sandbox_safe_execution():
    """Verify clean execution and output extraction in sandbox."""
    code = """
def adapt_payload(data: dict) -> dict:
    return {"customer_id": data.get("client_id", "default"), "email": "test@test.com"}
"""
    result = execute_adapter_in_sandbox(code, {"client_id": "c_441"})
    assert result.success is True
    assert result.output_payload == {"customer_id": "c_441", "email": "test@test.com"}
    assert result.error is None


def test_sandbox_blocks_unauthorized_imports():
    """Verify that importing system modules is blocked inside the sandbox."""
    code = """
def adapt_payload(data: dict) -> dict:
    import os
    return {"pwd": os.getcwd()}
"""
    result = execute_adapter_in_sandbox(code, {})
    assert result.success is False
    assert "ImportError" in (result.error or "")


def test_sandbox_catches_infinite_loop():
    """Verify timeout mechanism prevents hanging infinite loops."""
    code = """
def adapt_payload(data: dict) -> dict:
    while True:
        pass
    return data
"""
    result = execute_adapter_in_sandbox(code, {}, timeout_seconds=0.5)
    assert result.success is False
    assert "timed out" in (result.error or "").lower()


def test_sandbox_validation_against_pydantic():
    """Verify validate_adapted_payload works with Pydantic models."""
    valid_data = {
        "customer_id": "cust_123",
        "email": "user@domain.com",
        "first_name": "John",
        "last_name": "Doe",
        "total_orders": 2,
        "is_verified": True,
    }
    is_valid, instance, err = validate_adapted_payload(valid_data, ShopifyCustomerPayload)
    assert is_valid is True
    assert instance is not None
    assert instance.customer_id == "cust_123"

    invalid_data = {"customer_id": "cust_123"}  # missing email, names
    is_valid, _, err = validate_adapted_payload(invalid_data, ShopifyCustomerPayload)
    assert is_valid is False
    assert err is not None


def test_agent_perceive_and_plan_nodes():
    """Verify perceive and plan nodes generate clear diagnosis and steps."""
    schema = ShopifyCustomerPayload.model_json_schema()
    state: AgentState = {
        "source_name": "shopify",
        "raw_payload": {"user_identifier": "u_99", "email": "u@test.com", "first_name": "A", "last_name": "B"},
        "pydantic_error": "1 validation error for ShopifyCustomerPayload\ncustomer_id\n  Field required",
        "target_model_name": "ShopifyCustomerPayload",
        "target_schema": schema,
        "perceptions": "",
        "transformation_plan": "",
        "adapter_code": "",
        "adapted_payload": None,
        "validation_success": False,
        "current_error": None,
        "retry_count": 0,
        "max_retries": 3,
        "confidence_score": 0.0,
        "status": "in_progress",
        "execution_logs": [],
    }

    perceive_res = perceive_node(state)
    assert "perceptions" in perceive_res
    state["perceptions"] = perceive_res["perceptions"]

    plan_res = plan_node(state)
    assert "transformation_plan" in plan_res
    assert len(plan_res["transformation_plan"]) > 0


def test_act_node_generates_callable_function():
    """Verify act node produces python code with adapt_payload signature."""
    schema = ShopifyCustomerPayload.model_json_schema()
    state: AgentState = {
        "source_name": "shopify",
        "raw_payload": {"user_identifier": "u_99"},
        "pydantic_error": "customer_id missing",
        "target_model_name": "ShopifyCustomerPayload",
        "target_schema": schema,
        "perceptions": "customer_id renamed to user_identifier",
        "transformation_plan": "Map user_identifier to customer_id",
        "adapter_code": "",
        "adapted_payload": None,
        "validation_success": False,
        "current_error": None,
        "retry_count": 0,
        "max_retries": 3,
        "confidence_score": 0.0,
        "status": "in_progress",
        "execution_logs": [],
    }

    act_res = act_node(state)
    assert "adapter_code" in act_res
    assert "def adapt_payload(data: dict) -> dict:" in act_res["adapter_code"]


def test_run_healing_agent_shopify_drift():
    """End-to-end test of LangGraph agent healing a drifted Shopify webhook."""
    drifted_payload = {
        "user_identifier": "shopify_cust_99",  # Drifted field name
        "email": "neo@matrix.io",
        "first_name": "Thomas",
        "last_name": "Anderson",
        "total_orders": "5",  # Type drift: string instead of int
    }
    error_msg = "customer_id: Field required"

    result = run_healing_agent("shopify", drifted_payload, error_msg, max_retries=3)

    assert result["status"] == "success"
    assert result["validation_success"] is True
    assert result["confidence_score"] >= 0.80
    assert result["adapted_payload"]["customer_id"] == "shopify_cust_99"
    assert result["adapted_payload"]["total_orders"] == 5
    assert "def adapt_payload" in result["adapter_code"]
    assert len(result["execution_logs"]) > 0


def test_run_healing_agent_stripe_nested_drift():
    """End-to-end test of LangGraph agent healing a drifted nested Stripe webhook."""
    drifted_payload = {
        "event_id": "evt_test_7761",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730000000,
        "data": {
            "amount": -2500,  # Drift: negative amount
            "currency": "usd",
            "customer": {
                "id": "cus_john_01",
                # missing email!
                "country": "US",
            },
            "payment_method": {
                "type": "card",
                "card_brand": "visa",
                "last4": "4242",
            },
            "status": "succeeded",
        },
    }
    error_msg = "data.amount: Input should be greater than 0; data.customer.email: Field required"

    result = run_healing_agent("stripe", drifted_payload, error_msg, max_retries=3)

    assert result["status"] == "success"
    assert result["validation_success"] is True
    assert result["adapted_payload"]["data"]["amount"] > 0
    assert "email" in result["adapted_payload"]["data"]["customer"]


def test_reflect_node_exceeds_max_retries():
    """Verify reflect node marks as needs_human_review when max retries is reached."""
    state: AgentState = {
        "source_name": "shopify",
        "raw_payload": {},
        "pydantic_error": "Fatal missing",
        "target_model_name": "ShopifyCustomerPayload",
        "target_schema": {},
        "perceptions": "",
        "transformation_plan": "",
        "adapter_code": "",
        "adapted_payload": None,
        "validation_success": False,
        "current_error": "Irrecoverable error",
        "retry_count": 2,
        "max_retries": 3,
        "confidence_score": 0.0,
        "status": "in_progress",
        "execution_logs": [],
    }

    res = reflect_node(state)
    assert res["status"] == "needs_human_review"
    assert res["confidence_score"] == 0.0
    assert res["retry_count"] == 3
