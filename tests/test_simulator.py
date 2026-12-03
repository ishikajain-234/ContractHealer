from pathlib import Path
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.shopify import ShopifyCustomerPayload
from app.models.stripe import StripePaymentEvent
from app.simulator.drift_simulator import (
    DriftType,
    generate_all_drift_examples,
    generate_drifted_payload,
    get_base_payload,
)

client = TestClient(app)


def test_base_payloads_satisfy_pydantic_contracts():
    """Verify that canonical base payloads validate cleanly against original Pydantic models."""
    shopify_base = get_base_payload("shopify")
    validated_shopify = ShopifyCustomerPayload.model_validate(shopify_base)
    assert validated_shopify.customer_id == shopify_base["customer_id"]

    stripe_base = get_base_payload("stripe")
    validated_stripe = StripePaymentEvent.model_validate(stripe_base)
    assert validated_stripe.event_id == stripe_base["event_id"]


def test_all_shopify_drift_types_generate_successfully():
    """Verify each drift mutation produces expected drifted structures for Shopify."""
    for dt in DriftType:
        res = generate_drifted_payload("shopify", dt)
        assert res["source_name"] == "shopify"
        assert res["drift_type"] == dt.value
        assert len(res["description"]) > 0
        assert isinstance(res["drifted_payload"], dict)

        # Confirm drift actually mutated the payload
        if dt == DriftType.RENAME_FIELD:
            assert "user_identifier" in res["drifted_payload"]
            assert "customer_id" not in res["drifted_payload"]
        elif dt == DriftType.NEST_FIELD:
            assert "attributes" in res["drifted_payload"]
            assert "customer_id" not in res["drifted_payload"]
        elif dt == DriftType.MISSING_REQUIRED:
            assert "email" not in res["drifted_payload"]


def test_all_stripe_drift_types_generate_successfully():
    """Verify each drift mutation produces expected drifted structures for Stripe."""
    for dt in DriftType:
        res = generate_drifted_payload("stripe", dt)
        assert res["source_name"] == "stripe"
        assert res["drift_type"] == dt.value
        assert len(res["description"]) > 0
        assert isinstance(res["drifted_payload"], dict)

        if dt == DriftType.RENAME_FIELD:
            assert "eventId" in res["drifted_payload"]
            assert "event_id" not in res["drifted_payload"]
        elif dt == DriftType.NESTED_STRUCTURE_CHANGE:
            assert isinstance(res["drifted_payload"]["data"]["customer"], str)


def test_api_simulator_generate_endpoint():
    """Verify POST /api/v1/simulator/generate works as expected."""
    req_body = {
        "source_name": "shopify",
        "drift_type": "rename_field",
    }
    response = client.post("/api/v1/simulator/generate", json=req_body)
    assert response.status_code == 200
    data = response.json()
    assert data["source_name"] == "shopify"
    assert data["drift_type"] == "rename_field"
    assert "user_identifier" in data["drifted_payload"]
    assert "base_valid_payload" in data


def test_api_simulator_generate_invalid_inputs():
    """Verify 400 Bad Request on invalid drift_type or source."""
    bad_source = client.post("/api/v1/simulator/generate", json={"source_name": "unknown_src", "drift_type": "rename_field"})
    assert bad_source.status_code == 400

    bad_type = client.post("/api/v1/simulator/generate", json={"source_name": "shopify", "drift_type": "invalid_mutation"})
    assert bad_type.status_code == 400


def test_api_simulator_types_and_examples():
    """Verify GET /api/v1/simulator/types and GET /api/v1/simulator/examples/{source}."""
    res_types = client.get("/api/v1/simulator/types")
    assert res_types.status_code == 200
    types_data = res_types.json()
    assert len(types_data["supported_types"]) == len(DriftType)

    res_examples = client.get("/api/v1/simulator/examples/shopify")
    assert res_examples.status_code == 200
    ex_data = res_examples.json()
    assert ex_data["source_name"] == "shopify"
    assert "rename_field" in ex_data["examples"]
