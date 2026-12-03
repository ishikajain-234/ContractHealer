import json
from pathlib import Path
import sys

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_HMAC_SECRET
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, get_dlq_item, init_db, list_dlq_items
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_teardown_db():
    """Ensure database is initialized and clean before each test."""
    init_db()
    clear_dlq()
    yield
    clear_dlq()


def _send_signed_post(source: str, payload: dict | str, secret: str = DEFAULT_HMAC_SECRET):
    """Helper to send signed POST request."""
    if isinstance(payload, dict):
        body_bytes = json.dumps(payload).encode("utf-8")
    else:
        body_bytes = payload.encode("utf-8")

    sig = generate_hmac_signature(body_bytes, secret)
    return client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )


def test_health_check():
    """Test health endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "ContractHealer"}


def test_hmac_missing_signature_rejected():
    """Requests without HMAC signature should be rejected with 401."""
    payload = {"customer_id": "cust_123", "email": "a@b.com", "first_name": "A", "last_name": "B", "total_orders": 1}
    response = client.post("/api/v1/webhooks/shopify", json=payload)
    assert response.status_code == 401
    assert "signature" in response.json()["detail"].lower()


def test_hmac_invalid_signature_rejected():
    """Requests with forged HMAC signature should be rejected with 401."""
    body_bytes = b'{"customer_id": "cust_123"}'
    response = client.post(
        "/api/v1/webhooks/shopify",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": "sha256=invalidhex123456"},
    )
    assert response.status_code == 401


def test_unknown_source_rejected():
    """Unregistered webhook source should return 404."""
    response = _send_signed_post("salesforce", {"some": "data"})
    assert response.status_code == 404
    assert "Unknown webhook source" in response.json()["detail"]


def test_valid_shopify_webhook_accepted():
    """Valid Shopify payload should be validated and accepted with 200."""
    payload = {
        "customer_id": "shop_c_88219",
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": 4,
        "is_verified": True,
    }
    response = _send_signed_post("shopify", payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "accepted"
    assert data["source"] == "shopify"
    assert data["data"]["customer_id"] == "shop_c_88219"

    # Ensure nothing was added to DLQ
    assert len(list_dlq_items()) == 0


def test_invalid_shopify_webhook_quarantined_to_dlq():
    """Drifted/invalid Shopify payload (renamed field: customer_id -> client_id) should go to DLQ."""
    drifted_payload = {
        "client_id": "shop_c_88219",  # Field renamed by upstream API!
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": 4,
    }
    response = _send_signed_post("shopify", drifted_payload)
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "quarantined"
    assert "dlq_id" in data
    assert len(data["errors"]) > 0

    # Verify DLQ record
    dlq_id = data["dlq_id"]
    item = get_dlq_item(dlq_id)
    assert item is not None
    assert item["source"] == "shopify"
    assert item["status"] == "pending"
    assert item["retry_count"] == 0
    assert "Field required" in item["error_message"] or "customer_id" in item["error_message"]
    assert "client_id" in item["payload"]


def test_valid_stripe_nested_webhook_accepted():
    """Valid nested Stripe payload should be accepted with 200."""
    payload = {
        "event_id": "evt_test_12345",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730000000,
        "data": {
            "amount": 4999,
            "currency": "usd",
            "customer": {
                "id": "cus_99482",
                "email": "john.wick@continental.com",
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
    response = _send_signed_post("stripe", payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "accepted"
    assert data["data"]["event_id"] == "evt_test_12345"
    assert data["data"]["data"]["amount"] == 4999


def test_invalid_stripe_nested_webhook_quarantined_to_dlq():
    """Drifted nested Stripe payload (customer email missing, amount is negative) goes to DLQ."""
    drifted_payload = {
        "event_id": "evt_test_drifted",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730000000,
        "data": {
            "amount": -50,  # Invalid: amount must be > 0
            "currency": "usd",
            "customer": {
                "id": "cus_99482",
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
    response = _send_signed_post("stripe", drifted_payload)
    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "quarantined"
    dlq_id = data["dlq_id"]

    # Verify DLQ
    item = get_dlq_item(dlq_id)
    assert item is not None
    assert item["source"] == "stripe"
    assert item["status"] == "pending"
    assert "email" in item["error_message"]


def test_dlq_listing_and_detail_endpoints():
    """Ensure DLQ endpoints accurately report queued items."""
    # Send an invalid request
    _send_signed_post("shopify", {"first_name": "Incomplete"})

    # Check list endpoint
    list_res = client.get("/api/v1/dlq")
    assert list_res.status_code == 200
    res_data = list_res.json()
    assert res_data["count"] == 1
    item_id = res_data["items"][0]["id"]

    # Check detail endpoint
    item_res = client.get(f"/api/v1/dlq/{item_id}")
    assert item_res.status_code == 200
    assert item_res.json()["id"] == item_id
    assert item_res.json()["source"] == "shopify"
