#!/usr/bin/env python3
"""Interactive demonstration of the LangGraph Schema-Drift Healing Agent.

This script demonstrates:
1. Enqueuing a real-world drifted payload into the SQLite DLQ.
2. Fetching the failed DLQ record.
3. Invoking `run_healing_agent(source_name, payload, error_message)`.
4. Visualizing each step: Perceive -> Plan -> Act -> Sandbox -> Reflect.
5. Printing the generated Python adapter code and healed payload.

Usage:
    python tests/demo_agent.py
"""

from pathlib import Path
import json
import sys

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.agent.runner import run_healing_agent
from app.db.dlq import clear_dlq, enqueue_dlq, get_dlq_item, init_db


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
    print(f"\n{Colors.BOLD}{Colors.CYAN}{'=' * 70}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN} {text} {Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN}{'=' * 70}{Colors.RESET}\n")


def main() -> None:
    init_db()
    print_banner("ContractHealer Phase 2: LangGraph Agent Demonstration")

    # 1. Simulate a drifted Shopify webhook stored in DLQ
    drifted_shopify_payload = {
        "user_identifier": "usr_shopify_9921_drifted",  # Drift: renamed from customer_id
        "email": "alex.mercer@example.com",
        "first_name": "Alex",
        "last_name": "Mercer",
        "total_orders": "7",  # Drift: string instead of integer
    }
    pydantic_error = (
        "1 validation error for ShopifyCustomerPayload\n"
        "customer_id\n"
        "  Field required [type=missing, input_value={'user_identifier': ...}, input_type=dict]"
    )

    print(f"[*] Enqueueing drifted webhook into SQLite DLQ...")
    dlq_id = enqueue_dlq(
        source="shopify",
        payload=drifted_shopify_payload,
        error_message=pydantic_error,
    )
    print(f"[*] Quarantined DLQ ID: {Colors.YELLOW}{dlq_id}{Colors.RESET}")

    # 2. Fetch the quarantined item from DLQ
    item = get_dlq_item(dlq_id)
    assert item is not None
    source = item["source"]
    payload = json.loads(item["payload"])
    error_msg = item["error_message"]

    print(f"\n{Colors.BOLD}Failed DLQ Item Content:{Colors.RESET}")
    print(f"Source: {source}")
    print(f"Raw Drifted Payload:\n{json.dumps(payload, indent=2)}")
    print(f"Error Message: {error_msg.splitlines()[0]}")

    # 3. Trigger LangGraph Agent
    print_banner("Running Autonomous Healing Agent: Perceive -> Plan -> Act -> Sandbox -> Reflect")
    result = run_healing_agent(source, payload, error_msg, max_retries=3)

    # 4. Display Agent Logs
    print(f"{Colors.BOLD}Agent Node Execution Trail:{Colors.RESET}")
    for log in result["execution_logs"]:
        if "[PERCEIVE]" in log:
            print(f"{Colors.BLUE}{log}{Colors.RESET}")
        elif "[PLAN]" in log:
            print(f"{Colors.YELLOW}{log}{Colors.RESET}")
        elif "[ACT]" in log:
            print(f"{Colors.CYAN}{log}{Colors.RESET}")
        elif "[SANDBOX]" in log:
            print(f"{Colors.HEADER}{log}{Colors.RESET}")
        elif "[REFLECT]" in log:
            print(f"{Colors.GREEN}{log}{Colors.RESET}")
        else:
            print(log)

    # 5. Display Outcome
    print_banner("Healing Outcome & Generated Adapter")
    print(f"Agent Status:      {Colors.GREEN if result['status'] == 'success' else Colors.RED}{result['status']}{Colors.RESET}")
    print(f"Confidence Score:  {Colors.BOLD}{result['confidence_score']}{Colors.RESET}")
    print(f"Retries Attempted: {result['retry_count']}")
    print(f"Validation Pass:   {result['validation_success']}")

    print(f"\n{Colors.BOLD}Synthesized Python Adapter Code:{Colors.RESET}")
    print(f"{Colors.CYAN}{result['adapter_code']}{Colors.RESET}")

    print(f"\n{Colors.BOLD}Healed Output Payload (Pydantic-Compliant):{Colors.RESET}")
    print(json.dumps(result["adapted_payload"], indent=2))
    print(f"\n{Colors.BOLD}{Colors.GREEN}Phase 2 Demonstration Complete!{Colors.RESET}\n")


if __name__ == "__main__":
    main()
