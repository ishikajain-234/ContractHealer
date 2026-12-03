import copy
from enum import Enum
import logging
from typing import Any, Optional

logger = logging.getLogger("contract_healer.simulator")


class DriftType(str, Enum):
    """Supported schema drift mutation categories."""

    RENAME_FIELD = "rename_field"
    NEST_FIELD = "nest_field"
    TYPE_MISMATCH = "type_mismatch"
    MISSING_OPTIONAL = "missing_optional"
    MISSING_REQUIRED = "missing_required"
    MULTIPLE_DRIFTS = "multiple_drifts"
    NESTED_STRUCTURE_CHANGE = "nested_structure_change"


# Canonical baseline valid payloads
BASE_PAYLOADS: dict[str, dict[str, Any]] = {
    "shopify": {
        "customer_id": "cust_shopify_9921",
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": 4,
        "is_verified": True,
    },
    "stripe": {
        "event_id": "evt_stripe_44120",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730370000,
        "data": {
            "amount": 4999,
            "currency": "usd",
            "customer": {
                "id": "cus_99014",
                "email": "elena.fisher@uncharted.org",
                "country": "US",
            },
            "payment_method": {
                "type": "card",
                "card_brand": "visa",
                "last4": "4242",
            },
            "status": "succeeded",
        },
    },
}


def get_base_payload(source_name: str) -> dict[str, Any]:
    """Return a fresh copy of the canonical valid payload for a source."""
    source_key = source_name.lower().strip()
    if source_key not in BASE_PAYLOADS:
        raise ValueError(
            f"Unknown source '{source_name}'. Supported sources: {list(BASE_PAYLOADS.keys())}"
        )
    return copy.deepcopy(BASE_PAYLOADS[source_key])


def _mutate_shopify(drift_type: DriftType, base: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Apply specific schema drift mutation to Shopify customer payload."""
    mutated = copy.deepcopy(base)

    if drift_type == DriftType.RENAME_FIELD:
        # Renamed primary key
        mutated["user_identifier"] = mutated.pop("customer_id")
        desc = "Renamed field: 'customer_id' -> 'user_identifier'"

    elif drift_type == DriftType.NEST_FIELD:
        # Move customer_id under attributes object
        cid = mutated.pop("customer_id")
        mutated["attributes"] = {"customer_id": cid}
        desc = "Nested field: moved 'customer_id' under 'attributes.customer_id'"

    elif drift_type == DriftType.TYPE_MISMATCH:
        # Total orders negative string, is_verified string boolean
        mutated["total_orders"] = "-15"
        mutated["is_verified"] = "yes"
        desc = "Type mismatch: 'total_orders' is negative string, 'is_verified' is 'yes'"

    elif drift_type == DriftType.MISSING_OPTIONAL:
        # Remove optional fields that have defaults
        mutated.pop("is_verified", None)
        mutated.pop("total_orders", None)
        desc = "Missing optional fields: omitted 'is_verified' and 'total_orders'"

    elif drift_type == DriftType.MISSING_REQUIRED:
        # Omit required fields so it cannot be recovered automatically
        mutated.pop("first_name", None)
        mutated.pop("last_name", None)
        mutated.pop("email", None)
        desc = "Missing required fields: omitted 'first_name', 'last_name', and 'email' (irrecoverable)"

    elif drift_type == DriftType.MULTIPLE_DRIFTS:
        # Combined rename, type drift, and extra metadata
        mutated["client_id"] = mutated.pop("customer_id")
        mutated["total_orders"] = "-5"
        mutated["is_verified"] = "true"
        mutated["tags"] = ["vip", "newsletter"]
        desc = "Multiple drifts: renamed 'customer_id' -> 'client_id', string boolean, negative orders count"

    elif drift_type == DriftType.NESTED_STRUCTURE_CHANGE:
        # Envelop payload into upstream event wrapper
        mutated = {
            "event_type": "customer.created",
            "version": "2026-10",
            "data": mutated,
        }
        desc = "Nested structure change: wrapped customer fields inside 'data' container"

    else:
        raise ValueError(f"Unsupported drift type: {drift_type}")

    return mutated, desc


def _mutate_stripe(drift_type: DriftType, base: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Apply specific schema drift mutation to Stripe payment intent event payload."""
    mutated = copy.deepcopy(base)

    if drift_type == DriftType.RENAME_FIELD:
        mutated["eventId"] = mutated.pop("event_id")
        mutated["type"] = mutated.pop("event_type")
        mutated["timestamp"] = mutated.pop("created_at")
        desc = "Renamed fields: 'event_id' -> 'eventId', 'event_type' -> 'type', 'created_at' -> 'timestamp'"

    elif drift_type == DriftType.NEST_FIELD:
        # Move amount and currency into financials sub-object
        data_obj = mutated["data"]
        data_obj["financials"] = {
            "amount": data_obj.pop("amount"),
            "currency": data_obj.pop("currency"),
        }
        desc = "Nested field: moved 'amount' & 'currency' inside 'data.financials'"

    elif drift_type == DriftType.TYPE_MISMATCH:
        # Negative string amount and uppercase currency
        mutated["data"]["amount"] = "-8900"
        mutated["data"]["currency"] = "USD"
        desc = "Type mismatch: 'amount' is negative string '-8900', currency uppercase 'USD'"

    elif drift_type == DriftType.MISSING_OPTIONAL:
        # For Stripe where all subfields are specified, omit card brand/last4
        pm = mutated["data"]["payment_method"]
        pm.pop("card_brand", None)
        desc = "Missing optional details: omitted 'card_brand' from payment_method"

    elif drift_type == DriftType.MISSING_REQUIRED:
        # Delete critical customer and data objects entirely
        mutated.pop("data", None)
        desc = "Missing required fields: omitted entire 'data' object (irrecoverable)"

    elif drift_type == DriftType.MULTIPLE_DRIFTS:
        mutated["eventId"] = mutated.pop("event_id")
        mutated["data"]["amount"] = -4999
        mutated["data"]["currency"] = "EUR"
        mutated["data"]["customer"].pop("email", None)
        desc = "Multiple drifts: renamed 'event_id' -> 'eventId', negative amount, missing customer email"

    elif drift_type == DriftType.NESTED_STRUCTURE_CHANGE:
        # Customer ID is flat string, payment method is flat string
        cust_id = mutated["data"]["customer"]["id"]
        mutated["data"]["customer"] = cust_id
        mutated["data"]["payment_method"] = "card"
        desc = "Nested structure change: 'customer' is flat ID string, 'payment_method' is flat string 'card'"

    else:
        raise ValueError(f"Unsupported drift type: {drift_type}")

    return mutated, desc


def generate_drifted_payload(
    source_name: str,
    drift_type: str | DriftType,
) -> dict[str, Any]:
    """Generate a realistic drifted payload for the specified source and drift type.

    Args:
        source_name: 'shopify' or 'stripe'.
        drift_type: One of DriftType values (e.g. 'rename_field', 'type_mismatch').

    Returns:
        Dictionary containing:
            - source_name
            - drift_type
            - description
            - base_valid_payload
            - drifted_payload
    """
    source_key = source_name.lower().strip()
    if isinstance(drift_type, str):
        try:
            drift_enum = DriftType(drift_type.lower().strip())
        except ValueError:
            valid_types = [t.value for t in DriftType]
            raise ValueError(
                f"Invalid drift_type '{drift_type}'. Valid choices: {valid_types}"
            )
    else:
        drift_enum = drift_type

    base = get_base_payload(source_key)

    if source_key == "shopify":
        mutated, description = _mutate_shopify(drift_enum, base)
    elif source_key == "stripe":
        mutated, description = _mutate_stripe(drift_enum, base)
    else:
        raise ValueError(f"Source '{source_name}' not supported by simulator.")

    return {
        "source_name": source_key,
        "drift_type": drift_enum.value,
        "description": description,
        "base_valid_payload": base,
        "drifted_payload": mutated,
    }


def generate_all_drift_examples(source_name: str) -> dict[str, Any]:
    """Generate all supported drift variations for a given source."""
    source_key = source_name.lower().strip()
    examples: dict[str, Any] = {}

    for drift_type in DriftType:
        try:
            sample = generate_drifted_payload(source_key, drift_type)
            examples[drift_type.value] = {
                "description": sample["description"],
                "drifted_payload": sample["drifted_payload"],
            }
        except Exception as e:
            logger.warning("Could not generate drift %s for %s: %s", drift_type, source_key, e)

    return {
        "source_name": source_key,
        "total_drifts": len(examples),
        "examples": examples,
    }
