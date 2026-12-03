#!/usr/bin/env python3
"""Interactive test script for ContractHealer Phase 1.

Sends valid and drifted/invalid webhooks to the ContractHealer API,
verifies HMAC signatures, displays response status, and prints DLQ records.

Usage:
    python tests/send_webhooks.py [--url http://localhost:8000]
"""

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Optional

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import httpx

from app.config import DEFAULT_HMAC_SECRET
from app.core.security import generate_hmac_signature


class Colors:
    HEADER = "\033[95m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def print_section(title: str) -> None:
    print(f"\n{Colors.BOLD}{Colors.CYAN}{'=' * 65}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN} {title} {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN}{'=' * 65}{Colors.RESET}")


def send_webhook(
    client: httpx.Client,
    base_url: str,
    source: str,
    payload: dict[str, Any],
    secret: str = DEFAULT_HMAC_SECRET,
    custom_signature: Optional[str] = None,
) -> httpx.Response:
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = custom_signature or generate_hmac_signature(body_bytes, secret)
    url = f"{base_url}/api/v1/webhooks/{source}"

    response = client.post(
        url,
        content=body_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Signature-256": sig,
        },
    )
    return response


def run_demonstration(base_url: str, use_live_server: bool = True) -> None:
    print_section("ContractHealer Phase 1: Webhook & DLQ Demonstration")
    print(f"Target Gateway: {Colors.YELLOW}{base_url}{Colors.RESET}\n")

    if not use_live_server:
        from fastapi.testclient import TestClient
        from app.main import app

        http_client: Any = TestClient(app, base_url=base_url)
    else:
        http_client = httpx.Client(base_url=base_url, timeout=5.0)

    # 1. Health check
    try:
        health_resp = http_client.get(f"{base_url}/health")
        print(f"[*] Healthcheck: {Colors.GREEN}ONLINE{Colors.RESET} -> {health_resp.json()}")
    except Exception as exc:
        print(f"{Colors.RED}[!] Could not connect to live server: {exc}{Colors.RESET}")
        print("[*] Falling back to in-process TestClient mode...\n")
        from fastapi.testclient import TestClient
        from app.main import app

        http_client = TestClient(app, base_url=base_url)

    # 2. Case 1: Valid Shopify Webhook
    print_section("Case 1: Valid Shopify Customer Webhook (Expected: 200 Accepted)")
    valid_shopify = {
        "customer_id": "cust_shopify_9921",
        "email": "alex.mercer@example.com",
        "first_name": "Alex",
        "last_name": "Mercer",
        "total_orders": 3,
        "is_verified": True,
    }
    print(f"Payload sent:\n{json.dumps(valid_shopify, indent=2)}")
    res1 = send_webhook(http_client, base_url, "shopify", valid_shopify)
    print(f"HTTP Status: {Colors.GREEN}{res1.status_code}{Colors.RESET}")
    print(f"Response: {res1.json()}")

    # 3. Case 2: Invalid / Schema-Drifted Shopify Webhook
    print_section("Case 2: Schema-Drifted Shopify Webhook (Expected: 202 Quarantined)")
    drifted_shopify = {
        # Upstream API renamed 'customer_id' to 'user_identifier'
        "user_identifier": "cust_shopify_9921",
        "email": "alex.mercer@example.com",
        "first_name": "Alex",
        "last_name": "Mercer",
        "total_orders": 3,
    }
    print(f"Payload sent (Note: 'customer_id' changed to 'user_identifier'):\n{json.dumps(drifted_shopify, indent=2)}")
    res2 = send_webhook(http_client, base_url, "shopify", drifted_shopify)
    print(f"HTTP Status: {Colors.YELLOW}{res2.status_code} (Quarantined to DLQ){Colors.RESET}")
    print(f"Response: {json.dumps(res2.json(), indent=2)}")

    # 4. Case 3: Valid Nested Stripe Webhook
    print_section("Case 3: Valid Nested Stripe Webhook (Expected: 200 Accepted)")
    valid_stripe = {
        "event_id": "evt_stripe_44120",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730370000,
        "data": {
            "amount": 10500,
            "currency": "usd",
            "customer": {
                "id": "cus_99014",
                "email": "elena.fisher@uncharted.org",
                "country": "US",
            },
            "payment_method": {
                "type": "card",
                "card_brand": "mastercard",
                "last4": "5555",
            },
            "status": "succeeded",
        },
    }
    print(f"Payload sent:\n{json.dumps(valid_stripe, indent=2)}")
    res3 = send_webhook(http_client, base_url, "stripe", valid_stripe)
    print(f"HTTP Status: {Colors.GREEN}{res3.status_code}{Colors.RESET}")
    print(f"Response: {res3.json()}")

    # 5. Case 4: Invalid Nested Stripe Webhook
    print_section("Case 4: Schema-Drifted Stripe Webhook (Expected: 202 Quarantined)")
    drifted_stripe = {
        "event_id": "evt_stripe_44121",
        "event_type": "payment_intent.succeeded",
        "created_at": 1730370000,
        "data": {
            "amount": 10500,
            "currency": "usd",
            "customer": {
                "id": "cus_99014",
                # Upstream drift: 'email' was moved or deleted!
                "country": "US",
            },
            "payment_method": {
                "type": "card",
                "card_brand": "mastercard",
                "last4": "5555",
            },
            "status": "succeeded",
        },
    }
    print(f"Payload sent (Missing customer.email):\n{json.dumps(drifted_stripe, indent=2)}")
    res4 = send_webhook(http_client, base_url, "stripe", drifted_stripe)
    print(f"HTTP Status: {Colors.YELLOW}{res4.status_code} (Quarantined to DLQ){Colors.RESET}")
    print(f"Response: {json.dumps(res4.json(), indent=2)}")

    # 6. Inspect Dead-Letter Queue
    print_section("Current SQLite Dead-Letter Queue (DLQ) State")
    dlq_res = http_client.get(f"{base_url}/api/v1/dlq")
    dlq_data = dlq_res.json()
    print(f"Total Quarantined Items: {Colors.BOLD}{dlq_data['count']}{Colors.RESET}\n")
    for idx, item in enumerate(dlq_data.get("items", []), 1):
        print(f"Item #{idx}:")
        print(f"  DLQ ID:       {Colors.CYAN}{item['id']}{Colors.RESET}")
        print(f"  Source:       {item['source']}")
        print(f"  Status:       {Colors.YELLOW}{item['status']}{Colors.RESET}")
        print(f"  Created At:   {item['created_at']}")
        print(f"  Error Sample: {item['error_message'].splitlines()[0]}")
        print(f"  Raw Payload:  {item['payload']}")
        print("-" * 50)

    print(f"\n{Colors.BOLD}{Colors.GREEN}Phase 1 Demonstration Complete!{Colors.RESET}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test ContractHealer Webhooks & DLQ")
    parser.add_argument("--url", default="http://localhost:8000", help="Base URL of ContractHealer API")
    parser.add_argument("--in-process", action="store_true", help="Run with in-process TestClient")
    args = parser.parse_args()

    run_demonstration(args.url, use_live_server=not args.in_process)
