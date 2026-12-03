#!/usr/bin/env python3
"""ContractHealer Schema Drift Simulator CLI.

Generates intentional schema drift mutations across Shopify and Stripe payloads,
and optionally dispatches them to the ContractHealer webhook gateway to observe
quarantine and autonomous healing.

Usage:
    # 1. Preview all drift variations for Shopify
    python tests/run_drift_simulator.py --source shopify --drift all

    # 2. Generate a specific drift for Stripe
    python tests/run_drift_simulator.py --source stripe --drift rename_field

    # 3. Generate and send drifted payload to live gateway
    python tests/run_drift_simulator.py --source shopify --drift rename_field --send

    # 4. Generate, send, and automatically trigger agent healing
    python tests/run_drift_simulator.py --source stripe --drift multiple_drifts --send --heal
"""

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Optional

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import httpx

from app.config import DEFAULT_HMAC_SECRET
from app.core.security import generate_hmac_signature
from app.simulator.drift_simulator import (
    DriftType,
    generate_all_drift_examples,
    generate_drifted_payload,
)


class Colors:
    HEADER = "\033[95m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def print_banner(text: str) -> None:
    print(f"\n{Colors.BOLD}{Colors.CYAN}{'=' * 75}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN} {text} {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN}{'=' * 75}{Colors.RESET}\n")


def dispatch_payload(
    client: Any,
    base_url: str,
    source: str,
    payload: dict[str, Any],
    secret: str = DEFAULT_HMAC_SECRET,
) -> dict[str, Any]:
    """Send signed webhook payload to gateway."""
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = generate_hmac_signature(body_bytes, secret)
    url = f"{base_url}/api/v1/webhooks/{source}"

    res = client.post(
        url,
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )
    return {"status_code": res.status_code, "json": res.json()}


def trigger_healing(client: Any, base_url: str, dlq_id: str) -> dict[str, Any]:
    """Trigger healing endpoint on DLQ item."""
    url = f"{base_url}/api/v1/dlq/{dlq_id}/heal"
    res = client.post(url)
    return {"status_code": res.status_code, "json": res.json()}


def run_simulator(
    source_name: str,
    drift_type: str,
    send_to_gateway: bool = False,
    auto_heal: bool = False,
    base_url: str = "http://localhost:8000",
) -> None:
    print_banner(f"ContractHealer Drift Simulator: Source={source_name.upper()} | Drift={drift_type.upper()}")

    # Setup HTTP client if sending
    client: Any = None
    if send_to_gateway:
        try:
            test_c = httpx.Client(base_url=base_url, timeout=5.0)
            test_c.get(f"{base_url}/health")
            client = test_c
            print(f"[*] Gateway Connection: {Colors.GREEN}Connected to {base_url}{Colors.RESET}\n")
        except Exception:
            print(f"[*] Live server not reachable at {base_url}. Using in-process TestClient mode.\n")
            from fastapi.testclient import TestClient
            from app.main import app

            client = TestClient(app, base_url=base_url)

    types_to_run = [d.value for d in DriftType] if drift_type == "all" else [drift_type]

    for idx, dt in enumerate(types_to_run, 1):
        sample = generate_drifted_payload(source_name, dt)
        print(f"{Colors.BOLD}{Colors.YELLOW}[{idx}/{len(types_to_run)}] Drift Type: {dt}{Colors.RESET}")
        print(f"Description: {Colors.CYAN}{sample['description']}{Colors.RESET}")
        print(f"Drifted Payload:")
        print(json.dumps(sample["drifted_payload"], indent=2))

        if send_to_gateway and client:
            print(f"\n[*] Dispatching to Gateway POST /api/v1/webhooks/{source_name}...")
            dispatch_res = dispatch_payload(client, base_url, source_name, sample["drifted_payload"])
            status_code = dispatch_res["status_code"]
            resp_body = dispatch_res["json"]

            if status_code == 200:
                print(f"[*] Gateway Result: {Colors.GREEN}200 OK (Accepted / Auto-Adapted){Colors.RESET}")
                print(f"    Message: {resp_body.get('message')}")
            elif status_code == 202:
                dlq_id = resp_body.get("dlq_id")
                print(f"[*] Gateway Result: {Colors.YELLOW}202 Accepted (Quarantined to DLQ){Colors.RESET}")
                print(f"    DLQ Record ID: {Colors.BOLD}{dlq_id}{Colors.RESET}")
                print(f"    Errors: {resp_body.get('errors')}")

                if auto_heal and dlq_id:
                    print(f"[*] Auto-triggering Agent Healing on DLQ Item {dlq_id}...")
                    heal_res = trigger_healing(client, base_url, dlq_id)
                    h_status = heal_res["json"].get("status")
                    if h_status == "resolved":
                        print(f"[*] Agent Outcome: {Colors.GREEN}RESOLVED (Replay Success){Colors.RESET}")
                        print(f"    Confidence: {heal_res['json'].get('confidence_score')}")
                        print(f"    Healed Payload: {heal_res['json'].get('healed_payload')}")
                    else:
                        print(f"[*] Agent Outcome: {Colors.RED}{h_status.upper()}{Colors.RESET}")
                        print(f"    Retries: {heal_res['json'].get('retry_count')}")

        print("-" * 75)

    print(f"\n{Colors.BOLD}{Colors.GREEN}Drift Simulation Run Complete!{Colors.RESET}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ContractHealer Drift Simulator CLI")
    parser.add_argument(
        "--source",
        choices=["shopify", "stripe"],
        default="shopify",
        help="Target webhook source schema",
    )
    parser.add_argument(
        "--drift",
        choices=[d.value for d in DriftType] + ["all"],
        default="all",
        help="Type of schema drift to generate",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="Send generated payload(s) to the gateway",
    )
    parser.add_argument(
        "--heal",
        action="store_true",
        help="Trigger autonomous healing on any quarantined DLQ item",
    )
    parser.add_argument(
        "--url",
        default="http://localhost:8000",
        help="ContractHealer gateway URL",
    )

    args = parser.parse_args()
    run_simulator(
        source_name=args.source,
        drift_type=args.drift,
        send_to_gateway=args.send,
        auto_heal=args.heal,
        base_url=args.url,
    )
