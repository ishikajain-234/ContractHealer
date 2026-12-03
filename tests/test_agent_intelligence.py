from pathlib import Path
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pytest
from app.agent.runner import run_healing_agent
from app.agent.schema_analyzer import (
    analyze_schema_drift,
    build_actionable_plan,
    format_perceptions_text,
)
from app.models.shopify import ShopifyCustomerPayload
from app.models.stripe import StripePaymentEvent


def test_schema_analyzer_identifies_all_drift_categories():
    """Verify deep schema difference analyzer categorizes renames, types, moves, and missing."""
    target_schema = ShopifyCustomerPayload.model_json_schema()
    raw_payload = {
        "user_identifier": "usr_99",      # Renamed customer_id
        "attributes": {"email": "a@b.com"}, # Moved email
        "total_orders": "-10",             # Type mismatch & out of bounds
        "is_verified": "yes",             # Type mismatch string bool
    }
    pydantic_err = "customer_id: Field required; email: Field required"

    diff = analyze_schema_drift(raw_payload, target_schema, pydantic_err)

    # Renamed field detected
    renamed_targets = [r["to_field"] for r in diff["renamed_fields"]]
    assert "customer_id" in renamed_targets

    # Moved field detected
    moved_targets = [".".join(m["to_path"]) for m in diff["moved_fields"]]
    assert "email" in moved_targets

    # Type mismatches detected
    mismatch_fields = [t["field"] for t in diff["type_mismatches"]]
    assert "total_orders" in mismatch_fields or "is_verified" in mismatch_fields

    # Formatted output
    formatted = format_perceptions_text(diff)
    assert "[STRUCTURED SCHEMA DRIFT DIAGNOSIS]" in formatted
    assert "user_identifier" in formatted


def test_plan_builder_incorporates_retry_failure():
    """Verify plan builder specifically addresses previous sandbox failure on retries."""
    target_schema = ShopifyCustomerPayload.model_json_schema()
    diff = {
        "renamed_fields": [{"from_field": "client_id", "to_field": "customer_id", "value": "123"}],
        "moved_fields": [],
        "type_mismatches": [],
        "missing_required": [],
        "missing_optional": ["is_verified"],
        "nested_structure_changes": [],
    }

    # Attempt 1 plan
    plan_steps_1, text_1 = build_actionable_plan(diff, target_schema, previous_error=None, retry_attempt=1)
    actions_1 = [s["action"] for s in plan_steps_1]
    assert "RENAME" in actions_1
    assert "FIX_PREVIOUS_FAILURE" not in actions_1

    # Attempt 2 plan with sandbox feedback
    prev_err = "Sandbox returned: customer_id must be a string, got int"
    plan_steps_2, text_2 = build_actionable_plan(diff, target_schema, previous_error=prev_err, retry_attempt=2)
    actions_2 = [s["action"] for s in plan_steps_2]
    assert "FIX_PREVIOUS_FAILURE" in actions_2
    assert "must be a string" in text_2


def test_agent_outputs_rich_reasoning_trace():
    """Verify run_healing_agent returns a comprehensive reasoning_trace dictionary."""
    drifted_shopify = {
        "user_identifier": "usr_rich_trace_01",
        "email": "rich@trace.com",
        "first_name": "Rich",
        "last_name": "Trace",
        "total_orders": "3",
    }
    result = run_healing_agent("shopify", drifted_shopify, "customer_id missing", max_retries=3)

    assert result["status"] == "success"
    assert "reasoning_trace" in result

    trace = result["reasoning_trace"]
    assert "structured_perceptions" in trace
    assert "structured_plan" in trace
    assert "attempts" in trace
    assert len(trace["attempts"]) > 0
    assert trace["attempts"][0]["success"] is True
    assert "confidence_breakdown" in trace
    assert trace["confidence_breakdown"]["score"] >= 0.95


def test_confidence_scoring_graded_tiers():
    """Verify confidence score accurately reflects attempt tiers and fallbacks."""
    # 1. Clean first attempt pass
    res_clean = run_healing_agent(
        "shopify",
        {"user_identifier": "u1", "email": "e@t.com", "first_name": "A", "last_name": "B", "total_orders": 2, "is_verified": True},
        "customer_id missing",
    )
    assert 0.95 <= res_clean["confidence_score"] <= 1.0

    # 2. Fatal irrecoverable failure
    res_fatal = run_healing_agent(
        "shopify",
        {"garbage_data": True},
        "Fatal schema missing",
        max_retries=3,
    )
    assert res_fatal["status"] == "needs_human_review"
    assert res_fatal["confidence_score"] == 0.0
    assert res_fatal["reasoning_trace"]["confidence_breakdown"]["score"] == 0.0
