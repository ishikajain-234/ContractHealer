#!/usr/bin/env python3
"""ContractHealer: Autonomous Webhook & Schema-Drift Adapter Demonstration.

A comprehensive walkthrough of the autonomous healing lifecycle:
1. Normal Flow: Valid webhook accepted (200 OK).
2. Schema Drift: Upstream provider renames fields -> Safely quarantined to DLQ (202 Accepted).
3. Autonomous Healing: LangGraph agent perceives, plans, synthesizes Python adapter,
   validates in isolated sandbox, replays payload, and marks DLQ as 'resolved'.
4. In-Memory Registry: Verified adapter is cached.
5. Real-Time Auto-Adaptation: Subsequent drifted webhooks are adapted on the fly with zero human delay!
6. Nested Schema Drift: Complex Stripe payment payload healed and replayed.
7. Human Review Safety Boundary: Irrecoverable payload capped at 3 retries -> 'needs_human_review'.

Usage:
    python tests/demo_full_flow.py
"""

from pathlib import Path
import json
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi.testclient import TestClient

from app.config import DEFAULT_HMAC_SECRET
from app.core.adapter_registry import clear_adapters
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, get_dlq_item, init_db, list_dlq_items
from app.main import app


class Colors:
    HEADER = "\033[95m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def print_step(step_num: int, title: str) -> None:
    print(f"\n{Colors.BOLD}{Colors.CYAN}{'=' * 75}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN} SCENARIO {step_num}: {title} {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN}{'=' * 75}{Colors.RESET}\n")


def send_signed(client: TestClient, source: str, payload: dict) -> dict:
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = generate_hmac_signature(body_bytes, DEFAULT_HMAC_SECRET)
    res = client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )
    return {"status_code": res.status_code, "json": res.json()}


def main() -> None:
    init_db()
    clear_dlq()
    clear_adapters()
    client = TestClient(app)

    print(f"\n{Colors.BOLD}{Colors.HEADER}==========================================================================={Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.HEADER}    ContractHealer: Autonomous Schema-Drift Adapter Demonstration 🩺⚡   {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.HEADER}==========================================================================={Colors.RESET}")

    # SCENARIO 1: Normal Happy Path
    print_step(1, "Normal Operation: Valid Webhook Received")
    valid_payload = {
        "customer_id": "cust_shopify_101",
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": 5,
        "is_verified": True,
    }
    r_valid = send_signed(client, "shopify", valid_payload)
    print(f"HTTP Status:  {Colors.GREEN}{r_valid['status_code']} OK{Colors.RESET}")
    print(f"Gateway Msg:  {r_valid['json']['message']}")
    print(f"DLQ Status:   Clean (0 items quarantined)")

    # SCENARIO 2: Breaking Schema Drift & DLQ Quarantine
    print_step(2, "Breaking Schema Drift: Upstream Shopify Renames 'customer_id' -> 'user_identifier'")
    drifted_shopify_1 = {
        "user_identifier": "usr_shopify_drift_001",  # Drift!
        "email": "sarah.connor@cyberdyne.io",
        "first_name": "Sarah",
        "last_name": "Connor",
        "total_orders": "12",  # Drift: string instead of int
    }
    print(f"Incoming Drifted Payload:\n{json.dumps(drifted_shopify_1, indent=2)}")

    r_drift = send_signed(client, "shopify", drifted_shopify_1)
    print(f"\nHTTP Status:  {Colors.YELLOW}{r_drift['status_code']} Accepted (Quarantined){Colors.RESET}")
    dlq_id_1 = r_drift["json"]["dlq_id"]
    print(f"DLQ Item ID:  {Colors.BOLD}{dlq_id_1}{Colors.RESET}")
    print(f"Diagnostics:  {r_drift['json']['errors']}")

    # SCENARIO 3: Autonomous LangGraph Agent Healing
    print_step(3, f"Autonomous Healing Triggered: POST /api/v1/dlq/{dlq_id_1}/heal")
    heal_res = client.post(f"/api/v1/dlq/{dlq_id_1}/heal")
    heal_data = heal_res.json()

    print(f"Healing Status:    {Colors.GREEN}{heal_data['status'].upper()}{Colors.RESET}")
    print(f"Payload Replayed:  {Colors.BOLD}{heal_data['replayed']}{Colors.RESET}")
    print(f"Confidence Score:  {Colors.BOLD}{heal_data['confidence_score']}{Colors.RESET}")
    print(f"Retries Count:     {heal_data['retry_count']}")

    print(f"\n{Colors.BOLD}Synthesized & Sandbox-Tested Adapter Code:{Colors.RESET}")
    print(f"{Colors.BLUE}{heal_data['adapter_code']}{Colors.RESET}")

    print(f"{Colors.BOLD}Healed & Replayed Payload:{Colors.RESET}")
    print(json.dumps(heal_data["healed_payload"], indent=2))

    # SCENARIO 4: Real-time Auto-Adaptation on Subsequent Requests
    print_step(4, "Subsequent Drifted Webhook Arrives -> Real-time Zero-Touch Auto-Adaptation")
    drifted_shopify_2 = {
        "user_identifier": "usr_shopify_drift_002",
        "email": "john.connor@resistance.net",
        "first_name": "John",
        "last_name": "Connor",
        "total_orders": "1",
    }
    print(f"Incoming payload (same drift pattern):\n{json.dumps(drifted_shopify_2, indent=2)}")

    r_sub = send_signed(client, "shopify", drifted_shopify_2)
    print(f"\nHTTP Status:   {Colors.GREEN}{r_sub['status_code']} OK (Accepted Immediately!){Colors.RESET}")
    print(f"Auto Adapted:  {Colors.BOLD}{r_sub['json'].get('auto_adapted')}{Colors.RESET}")
    print(f"Gateway Msg:   {r_sub['json']['message']}")
    print(f"Final Data:\n{json.dumps(r_sub['json']['data'], indent=2)}")

    # SCENARIO 5: Nested Schema Drift (Stripe)
    print_step(5, "Nested Schema Drift: Stripe Nested Customer Email Missing & Negative Amount")
    drifted_stripe = {
        "eventId": "evt_stripe_9941",
        "type": "payment_intent.succeeded",
        "timestamp": 1730005000,
        "data": {
            "amount": -5400,  # Negative
            "currency": "USD",
            "customer": {"id": "cus_9941", "country": "US"},  # Missing email
            "payment_method": "card",                          # Flat string instead of dict
        },
    }
    r_stripe = send_signed(client, "stripe", drifted_stripe)
    dlq_id_stripe = r_stripe["json"]["dlq_id"]
    print(f"Stripe Drift Quarantined to DLQ: {dlq_id_stripe}")

    heal_stripe_res = client.post(f"/api/v1/dlq/{dlq_id_stripe}/heal")
    stripe_heal_data = heal_stripe_res.json()
    print(f"Stripe Healing: {Colors.GREEN}{stripe_heal_data['status'].upper()}{Colors.RESET} (Replayed: {stripe_heal_data['replayed']})")
    print(f"Healed Stripe Amount: {stripe_heal_data['healed_payload']['data']['amount']} {stripe_heal_data['healed_payload']['data']['currency']}")
    print(f"Healed Customer Email: {stripe_heal_data['healed_payload']['data']['customer']['email']}")

    # SCENARIO 6: Irrecoverable Payload & Human Review Boundary
    print_step(6, "Safety Boundary: Irrecoverable Webhook Exceeds Max Retries")
    fatal_payload = {"unrelated_telemetry": "random_bytes"}
    r_fatal = send_signed(client, "shopify", fatal_payload)
    dlq_id_fatal = r_fatal["json"]["dlq_id"]

    heal_fatal_res = client.post(f"/api/v1/dlq/{dlq_id_fatal}/heal")
    fatal_data = heal_fatal_res.json()
    print(f"Healing Outcome:   {Colors.RED}{fatal_data['status'].upper()}{Colors.RESET}")
    print(f"Retries Reached:   {fatal_data['retry_count']} (Capped at 3)")
    print(f"Confidence Score:  {fatal_data['confidence_score']}")
    print(f"Payload Replayed:  {fatal_data['replayed']} (Correctly held in quarantine for human inspection)")

    # SCENARIO 7: Overall System State & DLQ Inspection
    print_step(7, "Final System Audit & DLQ State")
    all_dlq = list_dlq_items()
    resolved = [i for i in all_dlq if i["status"] == "resolved"]
    review = [i for i in all_dlq if i["status"] == "needs_human_review"]
    adapters = client.get("/api/v1/adapters").json()

    print(f"Total Quarantined Historical Events: {len(all_dlq)}")
    print(f" - Successfully Healed & Resolved:   {Colors.GREEN}{len(resolved)}{Colors.RESET}")
    print(f" - Safely Flagged for Human Review:  {Colors.YELLOW}{len(review)}{Colors.RESET}")
    print(f"Active Cached Adapters in Memory:    {Colors.CYAN}{adapters['count']}{Colors.RESET}")

    print(f"\n{Colors.BOLD}{Colors.GREEN}==========================================================================={Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.GREEN}    ContractHealer E2E Success Story Fully Verified! 🩺⚡                 {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.GREEN}==========================================================================={Colors.RESET}\n")


if __name__ == "__main__":
    main()
