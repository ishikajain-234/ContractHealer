import json
import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_HMAC_SECRET
from app.core.adapter_registry import (
    clear_adapters,
    compute_payload_signature,
    get_adapter,
    record_adapter_outcome,
    register_adapter,
)
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, enqueue_dlq, init_db
from app.main import app
from app.services.alerting import (
    clear_alerts,
    dispatch_alert,
    list_alerts,
)
from app.services.healer_service import heal_dlq_item

client = TestClient(app)
TEST_SECRET = DEFAULT_HMAC_SECRET


@pytest.fixture(autouse=True)
def setup_teardown():
    init_db()
    clear_dlq()
    clear_adapters()
    clear_alerts()
    yield
    clear_dlq()
    clear_adapters()
    clear_alerts()


def send_signed(source: str, payload: dict, extra_headers: dict = None) -> any:
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = generate_hmac_signature(body_bytes, TEST_SECRET)
    headers = {
        "Content-Type": "application/json",
        "X-Signature-256": sig,
    }
    if extra_headers:
        headers.update(extra_headers)
    return client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers=headers,
    )


# -----------------------------------------------------------------------------
# 1. Multi-Topic Adapter Isolation & Fine-Grained Routing
# -----------------------------------------------------------------------------
def test_multi_topic_adapter_isolation():
    """Verify different webhook topics for the same vendor are cleanly isolated without collision."""
    source = "shopify"
    order_adapter = "def adapt_payload(data): return {'order_adapted': True}"
    customer_adapter = "def adapt_payload(data): return {'customer_adapted': True}"

    # Register adapters under specific topics
    register_adapter(source, order_adapter, confidence_score=0.95, topic="orders/create")
    register_adapter(source, customer_adapter, confidence_score=0.95, topic="customers/update")

    # Fetch with topic
    order_match = get_adapter(source, topic="orders/create")
    assert order_match is not None
    assert "order_adapted" in order_match["adapter_code"]

    customer_match = get_adapter(source, topic="customers/update")
    assert customer_match is not None
    assert "customer_adapted" in customer_match["adapter_code"]

    # Unknown topic gracefully falls back to source-level if available
    unknown_match = get_adapter(source, topic="inventory/update")
    assert unknown_match is None


# -----------------------------------------------------------------------------
# 2. Structural Drift Fingerprint Disambiguation & Fallback
# -----------------------------------------------------------------------------
def test_payload_structural_fingerprint_disambiguation():
    """Verify distinct structural drift shapes receive unique signatures and resolve correctly."""
    payload_a = {"user_identifier": "u1", "total_orders": 5, "email": "a@b.com"}
    payload_b = {"client_id": "c1", "meta": {"deep_key": "val"}}

    sig_a = compute_payload_signature(payload_a)
    sig_b = compute_payload_signature(payload_b)

    assert sig_a != sig_b

    # Register adapter keyed by signature
    adapter_a = "def adapt_payload(data): return {'sig_a': True}"
    register_adapter("stripe", adapter_a, confidence_score=0.92, signature=sig_a)

    # Resolution via payload object
    matched = get_adapter("stripe", payload=payload_a)
    assert matched is not None
    assert "sig_a" in matched["adapter_code"]

    # Resolution via signature directly
    matched_sig = get_adapter("stripe", signature=sig_a)
    assert matched_sig is not None

    # Payload B should not match payload A's signature adapter
    unmatched = get_adapter("stripe", payload=payload_b)
    assert unmatched is None


# -----------------------------------------------------------------------------
# 3. Automated Alert Notification Dispatch on Circuit Breaker Degradation
# -----------------------------------------------------------------------------
def test_alert_dispatched_when_circuit_breaker_trips():
    """Verify critical alert is dispatched to audit log when adapter fails live validation."""
    source = "shopify"
    adapter_code = "def adapt_payload(data): return {'bad': True}"
    register_adapter(source, adapter_code, confidence_score=0.90)

    # Simulate live execution failure
    record_adapter_outcome(source, success=False)

    alerts = list_alerts()
    assert len(alerts) >= 1
    cb_alert = next((a for a in alerts if a["event_type"] == "circuit_breaker_tripped"), None)
    assert cb_alert is not None
    assert cb_alert["severity"] == "CRITICAL"
    assert "shopify" in cb_alert["source"]
    assert "DEGRADED" in cb_alert["message"]


# -----------------------------------------------------------------------------
# 4. Automated Alert Notification Dispatch on Needs Human Review
# -----------------------------------------------------------------------------
def test_alert_dispatched_when_dlq_item_needs_human_review():
    """Verify critical alert is dispatched when autonomous healing encounters irrecoverable drift."""
    # Enqueue a payload that is missing required fields (customer_id, email, total_orders)
    irrecoverable_payload = {
        "unrelated_field": "nothing_useful_here",
        "random_noise": 12345,
    }
    dlq_id = enqueue_dlq(
        source="shopify",
        payload=irrecoverable_payload,
        error_message="Missing required fields: customer_id, email",
    )

    # Trigger healing
    result = heal_dlq_item(dlq_id)
    assert result["status"] == "needs_human_review"

    # Check that incident alert was fired
    alerts = list_alerts()
    hr_alert = next((a for a in alerts if a["event_type"] == "needs_human_review"), None)
    assert hr_alert is not None
    assert hr_alert["severity"] == "CRITICAL"
    assert hr_alert["item_id"] == dlq_id
    assert "shopify" in hr_alert["source"]


# -----------------------------------------------------------------------------
# 5. Live Gateway API Topic Header Integration & Alerts Endpoint
# -----------------------------------------------------------------------------
def test_live_gateway_topic_header_and_alerts_api():
    """Verify live HTTP webhook gateway utilizes topic headers and /api/v1/alerts endpoint."""
    # 1. Check alerts endpoint initially empty
    resp_init = client.get("/api/v1/alerts")
    assert resp_init.status_code == 200
    assert resp_init.json()["count"] == 0

    # 2. Register topic-specific adapter
    valid_adapted_shopify = """
def adapt_payload(data: dict) -> dict:
    import copy
    adapted = copy.deepcopy(data)
    if "user_identifier" in adapted:
        adapted["customer_id"] = adapted.pop("user_identifier")
    if isinstance(adapted.get("total_orders"), str):
        adapted["total_orders"] = int(adapted["total_orders"])
    return adapted
"""
    register_adapter(
        source_name="shopify",
        adapter_code=valid_adapted_shopify,
        confidence_score=0.98,
        topic="customers/create",
    )

    # 3. Send webhook with X-Shopify-Topic header matching topic
    drifted_payload = {
        "user_identifier": "cust_shopify_1234",
        "email": "test@example.com",
        "first_name": "Test",
        "last_name": "User",
        "total_orders": "10",
        "is_verified": True,
    }
    resp = send_signed(
        "shopify",
        drifted_payload,
        extra_headers={"X-Shopify-Topic": "customers/create"},
    )
    assert resp.status_code == 200
    json_data = resp.json()
    assert json_data["status"] == "accepted"
    assert json_data["auto_adapted"] is True
    assert json_data["topic"] == "customers/create"

    # 4. Dispatch a manual alert and verify /api/v1/alerts
    dispatch_alert(
        event_type="anomalous_payload",
        source="shopify",
        message="Simulated anomaly test alert",
        severity="WARNING",
    )
    resp_alerts = client.get("/api/v1/alerts")
    assert resp_alerts.status_code == 200
    data = resp_alerts.json()
    assert data["count"] >= 1
    assert any(a["event_type"] == "anomalous_payload" for a in data["alerts"])

    # 5. Clear alerts endpoint
    resp_clear = client.delete("/api/v1/alerts")
    assert resp_clear.status_code == 200
    resp_after = client.get("/api/v1/alerts")
    assert resp_after.json()["count"] == 0
