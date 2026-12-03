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
from app.core.adapter_registry import clear_adapters, get_adapter, list_adapters, register_adapter
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, enqueue_dlq, get_dlq_item, init_db
from app.main import app
from app.services.healer_service import heal_dlq_item, heal_pending_dlq_items

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_teardown():
    """Ensure clean database and empty adapter cache for each test."""
    init_db()
    clear_dlq()
    clear_adapters()
    yield
    clear_dlq()
    clear_adapters()


def _send_signed_post(source: str, payload: dict | str, secret: str = DEFAULT_HMAC_SECRET):
    """Helper to send signed POST request."""
    body_bytes = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else payload.encode("utf-8")
    sig = generate_hmac_signature(body_bytes, secret)
    return client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )


def test_in_memory_adapter_registry():
    """Verify storing, retrieving, listing, and clearing adapters in memory."""
    assert len(list_adapters()) == 0

    record = register_adapter(
        source_name="shopify",
        adapter_code="def adapt_payload(data: dict) -> dict:\n    return data",
        confidence_score=0.95,
        metadata={"note": "unit test"},
    )
    assert record["source"] == "shopify"
    assert record["confidence_score"] == 0.95

    cached = get_adapter("shopify")
    assert cached is not None
    assert cached["confidence_score"] == 0.95

    assert len(list_adapters()) == 1

    clear_adapters()
    assert len(list_adapters()) == 0
    assert get_adapter("shopify") is None


def test_heal_dlq_item_service_success():
    """Verify heal_dlq_item resolves item, updates SQLite, caches adapter, and replays."""
    drifted_shopify = {
        "user_identifier": "usr_c_8899",
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": "3",
    }
    dlq_id = enqueue_dlq("shopify", drifted_shopify, "customer_id: Field required")

    # Item initially pending
    initial_row = get_dlq_item(dlq_id)
    assert initial_row["status"] == "pending"
    assert initial_row["adapter_code"] is None

    # Heal item
    result = heal_dlq_item(dlq_id)
    assert result["status"] == "resolved"
    assert result["replayed"] is True
    assert result["confidence_score"] >= 0.80

    # Verify SQLite row was updated
    updated_row = get_dlq_item(dlq_id)
    assert updated_row["status"] == "resolved"
    assert updated_row["adapter_code"] is not None
    assert "def adapt_payload" in updated_row["adapter_code"]

    # Verify in-memory cache was populated
    cached_adapter = get_adapter("shopify")
    assert cached_adapter is not None
    assert cached_adapter["adapter_code"] == updated_row["adapter_code"]


def test_api_heal_single_dlq_item():
    """Verify POST /api/v1/dlq/{dlq_id}/heal API endpoint."""
    drifted_shopify = {
        "user_identifier": "cust_api_123",
        "email": "john.wick@continental.com",
        "first_name": "John",
        "last_name": "Wick",
        "total_orders": 1,
    }
    dlq_id = enqueue_dlq("shopify", drifted_shopify, "customer_id missing")

    response = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "resolved"
    assert data["replayed"] is True
    assert data["dlq_id"] == dlq_id
    assert "healed_payload" in data
    assert data["healed_payload"]["customer_id"] == "cust_api_123"


def test_api_heal_pending_batch():
    """Verify POST /api/v1/dlq/heal-pending batch processes multiple items."""
    # Enqueue 1 Shopify and 1 Stripe drifted webhook
    dlq1 = enqueue_dlq("shopify", {"user_identifier": "s1", "email": "s@e.com", "first_name": "A", "last_name": "B"}, "err")
    dlq2 = enqueue_dlq(
        "stripe",
        {
            "event_id": "evt_b1",
            "event_type": "payment_intent.succeeded",
            "created_at": 1730000000,
            "data": {
                "amount": -100,
                "currency": "usd",
                "customer": {"id": "c1", "country": "US"},
                "payment_method": {"type": "card", "card_brand": "visa", "last4": "1111"},
                "status": "succeeded",
            },
        },
        "err",
    )

    response = client.post("/api/v1/dlq/heal-pending?limit=10")
    assert response.status_code == 200
    summary = response.json()
    assert summary["total_processed"] == 2
    assert summary["resolved_count"] == 2
    assert summary["needs_human_review_count"] == 0

    # Ensure both are resolved in DB
    assert get_dlq_item(dlq1)["status"] == "resolved"
    assert get_dlq_item(dlq2)["status"] == "resolved"


def test_api_list_cached_adapters():
    """Verify GET /api/v1/adapters returns all cached adapters."""
    register_adapter("shopify", "def adapt_payload(data): return data", 0.9)
    register_adapter("stripe", "def adapt_payload(data): return data", 0.85)

    response = client.get("/api/v1/adapters")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 2
    sources = [a["source"] for a in data["adapters"]]
    assert "shopify" in sources
    assert "stripe" in sources


def test_auto_adapt_subsequent_incoming_webhooks():
    """Verify that once an adapter is cached, subsequent incoming drifted webhooks are auto-healed!"""
    # 1. Send first drifted webhook -> goes to DLQ
    drifted_payload = {
        "user_identifier": "auto_client_001",
        "email": "auto@test.io",
        "first_name": "Auto",
        "last_name": "Bot",
        "total_orders": 2,
    }
    r1 = _send_signed_post("shopify", drifted_payload)
    assert r1.status_code == 202
    dlq_id = r1.json()["dlq_id"]

    # 2. Heal the DLQ item -> adapter is cached in memory
    heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
    assert heal_res.status_code == 200
    assert heal_res.json()["status"] == "resolved"

    # 3. Send a second drifted webhook with the same drift pattern
    subsequent_payload = {
        "user_identifier": "auto_client_002",
        "email": "auto2@test.io",
        "first_name": "Auto2",
        "last_name": "Bot",
        "total_orders": 5,
    }
    r2 = _send_signed_post("shopify", subsequent_payload)
    # This should be automatically healed in real-time by the cached adapter!
    assert r2.status_code == 200
    res_data = r2.json()
    assert res_data["status"] == "accepted"
    assert res_data["auto_adapted"] is True
    assert res_data["data"]["customer_id"] == "auto_client_002"
