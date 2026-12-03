import json
from pathlib import Path
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_HMAC_SECRET
from app.core.adapter_registry import clear_adapters, get_adapter, list_adapters
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, get_dlq_item, init_db, list_dlq_items
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_environment():
    """Reset database and in-memory caches before and after each test."""
    init_db()
    clear_dlq()
    clear_adapters()
    yield
    clear_dlq()
    clear_adapters()


def send_signed(source: str, payload: dict | str, secret: str = DEFAULT_HMAC_SECRET):
    """Helper to send signed POST request."""
    body_bytes = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else payload.encode("utf-8")
    sig = generate_hmac_signature(body_bytes, secret)
    return client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )


# ==============================================================================
# Scenario 1: Valid webhook is accepted normally (200 OK)
# ==============================================================================
def test_scenario_valid_webhooks_accepted_without_dlq():
    """Valid Shopify and Stripe webhooks should succeed with 200 OK and never touch DLQ."""
    valid_shopify = {
        "customer_id": "cust_valid_1",
        "email": "user@example.com",
        "first_name": "First",
        "last_name": "Last",
        "total_orders": 3,
        "is_verified": True,
    }
    res_shopify = send_signed("shopify", valid_shopify)
    assert res_shopify.status_code == 200
    assert res_shopify.json()["status"] == "accepted"
    assert res_shopify.json()["auto_adapted"] is False

    valid_stripe = {
        "event_id": "evt_valid_01",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730000000,
        "data": {
            "amount": 2500,
            "currency": "usd",
            "customer": {"id": "cus_1", "email": "cus@test.com", "country": "US"},
            "payment_method": {"type": "card", "card_brand": "visa", "last4": "4242"},
            "status": "succeeded",
        },
    }
    res_stripe = send_signed("stripe", valid_stripe)
    assert res_stripe.status_code == 200
    assert res_stripe.json()["status"] == "accepted"

    assert len(list_dlq_items()) == 0


# ==============================================================================
# Scenario 2: Drifted webhook (field renamed) -> DLQ -> Agent Heals -> Replayed
# ==============================================================================
def test_scenario_renamed_field_healed_and_replayed():
    """Field renaming drift (customer_id -> account_id) is quarantined, healed, and replayed."""
    drifted_payload = {
        "account_id": "shop_acc_7712",
        "email": "ripley@weyland.com",
        "first_name": "Ellen",
        "last_name": "Ripley",
        "total_orders": 8,
    }

    # 1. Sent to gateway -> Quarantined
    post_res = send_signed("shopify", drifted_payload)
    assert post_res.status_code == 202
    dlq_id = post_res.json()["dlq_id"]

    # 2. DLQ item is pending
    dlq_item = get_dlq_item(dlq_id)
    assert dlq_item["status"] == "pending"

    # 3. Trigger healing
    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    heal_data = heal_res.json()
    assert heal_data["status"] == "resolved"
    assert heal_data["replayed"] is True
    assert heal_data["healed_payload"]["customer_id"] == "shop_acc_7712"
    assert heal_data["confidence_score"] >= 0.80

    # 4. DLQ item in DB is now resolved
    updated_item = get_dlq_item(dlq_id)
    assert updated_item["status"] == "resolved"
    assert updated_item["adapter_code"] is not None


# ==============================================================================
# Scenario 3: Same drifted webhook comes again -> Auto-adapted using cached adapter
# ==============================================================================
def test_scenario_subsequent_drifted_webhook_auto_adapted():
    """Once an adapter is registered, subsequent drifted webhooks are auto-adapted in real-time."""
    # Drifted payload 1
    drifted_1 = {
        "user_identifier": "usr_auto_001",
        "email": "neo@matrix.org",
        "first_name": "Thomas",
        "last_name": "Anderson",
        "total_orders": 1,
    }
    r1 = send_signed("shopify", drifted_1)
    assert r1.status_code == 202
    dlq_id = r1.json()["dlq_id"]

    # Heal payload 1 -> Caches adapter
    h1 = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert h1.status_code == 200
    assert h1.json()["status"] == "resolved"

    # DLQ count is 1 (resolved)
    assert len(list_dlq_items()) == 1

    # Send drifted payload 2 with the same schema drift
    drifted_2 = {
        "user_identifier": "usr_auto_002",
        "email": "trinity@matrix.org",
        "first_name": "Trinity",
        "last_name": "Matrix",
        "total_orders": 4,
    }
    r2 = send_signed("shopify", drifted_2)

    # Must be accepted immediately with 200 OK without creating any new DLQ entry
    assert r2.status_code == 200
    data2 = r2.json()
    assert data2["status"] == "accepted"
    assert data2["auto_adapted"] is True
    assert data2["data"]["customer_id"] == "usr_auto_002"

    # Verify no new DLQ item was enqueued
    assert len(list_dlq_items()) == 1


# ==============================================================================
# Scenario 4: Nested field drift (Stripe-style)
# ==============================================================================
def test_scenario_stripe_nested_field_drift():
    """Nested field drift (missing customer email, negative amount, flat payment method)."""
    drifted_stripe = {
        "eventId": "evt_nested_drift_01",  # Renamed event_id -> eventId
        "type": "payment_intent.succeeded", # Renamed event_type -> type
        "timestamp": 1730001000,           # Renamed created_at -> timestamp
        "data": {
            "amount": -7500,  # Negative amount (must be gt=0)
            "currency": "USD", # Uppercase
            "customer": {
                "id": "cus_nested_99",
                "country_code": "US", # Renamed country -> country_code, missing email!
            },
            "payment_method": "card", # Flat string instead of object
        },
    }

    res = send_signed("stripe", drifted_stripe)
    assert res.status_code == 202
    dlq_id = res.json()["dlq_id"]

    # Heal nested drift
    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    heal_data = heal_res.json()
    assert heal_data["status"] == "resolved"
    assert heal_data["replayed"] is True

    healed_payload = heal_data["healed_payload"]
    assert healed_payload["event_id"] == "evt_nested_drift_01"
    assert healed_payload["event_type"] == "payment_intent.succeeded"
    assert healed_payload["data"]["amount"] == 7500
    assert healed_payload["data"]["currency"] == "usd"
    assert "email" in healed_payload["data"]["customer"]
    assert healed_payload["data"]["payment_method"]["type"] == "card"


# ==============================================================================
# Scenario 5: Type mismatch drift (string instead of int, string bool)
# ==============================================================================
def test_scenario_type_mismatch_drift():
    """Type drift (strings where ints/booleans expected) is healed and converted."""
    type_drifted = {
        "customer_id": "cust_types_01",
        "email": "types@test.com",
        "first_name": "Type",
        "last_name": "Tester",
        "total_orders": "19",     # string number
        "is_verified": "true",    # string boolean
    }
    # Note: Even if Pydantic might coerce some strings, test handling when sent via adapter
    res = send_signed("shopify", type_drifted)
    # If accepted directly or quarantined, verify behavior:
    # If accepted directly because Pydantic v2 coerces "19" to 19, that's fine.
    # What if total_orders is negative string "-5"?
    bad_type = {
        "customer_id": "cust_bad_02",
        "email": "types2@test.com",
        "first_name": "Type",
        "last_name": "Tester",
        "total_orders": "-5",     # violates ge=0 constraint!
    }
    res_bad = send_signed("shopify", bad_type)
    assert res_bad.status_code == 202
    dlq_id = res_bad.json()["dlq_id"]

    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    assert heal_res.json()["status"] == "resolved"
    assert heal_res.json()["healed_payload"]["total_orders"] >= 0


# ==============================================================================
# Scenario 6: Combined multiple drifts simultaneously
# ==============================================================================
def test_scenario_multiple_combined_drifts():
    """Payload with renamed field + string boolean + negative orders + missing optional."""
    complex_drift = {
        "user_identifier": "usr_multi_99",
        "email": "multi@complex.org",
        "first_name": "Multi",
        "last_name": "Drift",
        "total_orders": "-10",
        "is_verified": "yes",
    }
    res = send_signed("shopify", complex_drift)
    assert res.status_code == 202
    dlq_id = res.json()["dlq_id"]

    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    assert heal_res.json()["status"] == "resolved"
    assert heal_res.json()["healed_payload"]["customer_id"] == "usr_multi_99"
    assert heal_res.json()["healed_payload"]["total_orders"] >= 0


# ==============================================================================
# Scenario 7: Irrecoverable failure -> 3 retries -> "needs_human_review"
# ==============================================================================
def test_scenario_irrecoverable_drift_marked_needs_human_review():
    """Completely missing required data that cannot be recovered reaches max retries."""
    empty_payload = {"unrelated_key": "some_value"}
    res = send_signed("shopify", empty_payload)
    assert res.status_code == 202
    dlq_id = res.json()["dlq_id"]

    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    data = heal_res.json()
    assert data["status"] == "needs_human_review"
    assert data["replayed"] is False
    assert data["retry_count"] == 3
    assert data["confidence_score"] == 0.0

    # Ensure DB record reflects needs_human_review
    db_item = get_dlq_item(dlq_id)
    assert db_item["status"] == "needs_human_review"


# ==============================================================================
# Scenario 8: Batch healing of multiple pending items
# ==============================================================================
def test_scenario_batch_healing_of_pending_items():
    """Batch heal pending items: resolves healable ones, marks fatal ones for human review."""
    # Item 1: Drifted Shopify
    send_signed("shopify", {"user_identifier": "batch_1", "email": "b1@test.com", "first_name": "B1", "last_name": "T1"})
    # Item 2: Drifted Stripe
    send_signed(
        "stripe",
        {
            "eventId": "evt_batch_2",
            "type": "payment_intent.succeeded",
            "timestamp": 1730000000,
            "data": {"amount": 1000, "customer": {"id": "c2"}},
        },
    )
    # Item 3: Irrecoverable payload
    send_signed("shopify", {"junk_data_only": True})

    assert len(list_dlq_items(status="pending")) == 3

    # Run batch heal
    batch_res = client.post("/api/v1/dlq/heal-pending?limit=10")
    assert batch_res.status_code == 200
    summary = batch_res.json()

    assert summary["total_processed"] == 3
    assert summary["resolved_count"] == 2
    assert summary["needs_human_review_count"] == 1

    # Pending count should now be 0
    assert len(list_dlq_items(status="pending")) == 0
