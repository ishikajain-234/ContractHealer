#!/usr/bin/env python3
"""ContractHealer Evaluation Benchmark Suite.

Evaluates end-to-end healing accuracy, latency, cache speedup, confidence scoring,
guardrail enforcement, and edge-case handling across all supported drift categories
and adversarial scenarios.

Usage:
    python evaluate.py
"""

import json
import logging
import statistics
import time
from typing import Any

from fastapi.testclient import TestClient

from app.config import DEFAULT_HMAC_SECRET
from app.core.adapter_registry import clear_adapters, get_adapter, record_adapter_outcome, register_adapter
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, init_db
from app.main import app
from app.sandbox.executor import execute_adapter_in_sandbox, validate_code_security
from app.services.alerting import clear_alerts, list_alerts
from app.simulator.drift_simulator import DriftType, generate_drifted_payload, get_base_payload

logging.disable(logging.CRITICAL)


def _send_signed(client: TestClient, source: str, payload: Any, secret: str = DEFAULT_HMAC_SECRET) -> tuple[Any, float]:
    body_bytes = (
        json.dumps(payload).encode("utf-8")
        if isinstance(payload, dict)
        else str(payload).encode("utf-8")
    )
    sig = generate_hmac_signature(body_bytes, secret)
    t0 = time.perf_counter()
    res = client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return res, elapsed_ms


def run_evaluation() -> dict[str, Any]:
    init_db()
    clear_dlq()
    clear_adapters()
    clear_alerts()

    client = TestClient(app)

    drift_results: list[dict[str, Any]] = []
    recoverable_total = 0
    recoverable_healed = 0
    direct_accepted_count = 0
    quarantined_recoverable_total = 0
    quarantined_recoverable_healed = 0
    irrecoverable_total = 0
    irrecoverable_flagged = 0
    first_attempt_heals = 0

    heal_latencies_ms: list[float] = []
    cached_adapt_latencies_ms: list[float] = []
    baseline_accept_latencies_ms: list[float] = []
    confidences: list[float] = []

    # 1. Baseline valid webhooks latency
    for src in ("shopify", "stripe"):
        clear_dlq()
        clear_adapters()
        res, ms = _send_signed(client, src, get_base_payload(src))
        assert res.status_code == 200
        baseline_accept_latencies_ms.append(ms)

    # 2. All 7 drift categories x 2 sources (14 scenarios)
    for src in ("shopify", "stripe"):
        for drift in DriftType:
            clear_dlq()
            clear_adapters()
            clear_alerts()

            sim = generate_drifted_payload(src, drift)
            mutated = sim["drifted_payload"]
            expected_recoverable = drift != DriftType.MISSING_REQUIRED

            # Step A: Send drifted webhook
            res1, ingest_ms = _send_signed(client, src, mutated)
            if res1.status_code == 200 and res1.json().get("status") == "accepted":
                # Schema-tolerant optional omission accepted directly via Pydantic defaults
                recoverable_total += 1
                recoverable_healed += 1
                direct_accepted_count += 1
                drift_results.append(
                    {
                        "source": src,
                        "drift_type": drift.value,
                        "expected_recoverable": expected_recoverable,
                        "outcome": "direct_accepted_defaults",
                        "quarantined": False,
                        "heal_status": "accepted_directly",
                        "replayed": False,
                        "auto_adapted_repeat": False,
                        "retries": 0,
                        "confidence": 1.0,
                        "heal_latency_ms": round(ingest_ms, 1),
                        "cache_latency_ms": None,
                    }
                )
                continue

            quarantined = res1.status_code == 202 and res1.json().get("status") == "quarantined"
            dlq_id = res1.json().get("dlq_id")

            # Step B: Heal DLQ item
            t0 = time.perf_counter()
            heal_res = client.post(f"/api/v1/dlq/{dlq_id}/heal")
            heal_ms = (time.perf_counter() - t0) * 1000.0
            heal_data = heal_res.json()
            status = heal_data.get("status")
            confidence = float(heal_data.get("confidence_score", 0.0))
            retries = int(heal_data.get("retry_count", 0))
            replayed = bool(heal_data.get("replayed", False))

            # Step C: Repeat drifted webhook -> measure cached auto-adaptation
            auto_adapted = False
            cache_ms = None
            if status == "resolved":
                res2, cache_ms = _send_signed(client, src, mutated)
                auto_adapted = res2.status_code == 200 and res2.json().get("auto_adapted") is True
                cached_adapt_latencies_ms.append(cache_ms)

            if expected_recoverable:
                recoverable_total += 1
                quarantined_recoverable_total += 1
                if status == "resolved" and replayed and auto_adapted:
                    recoverable_healed += 1
                    quarantined_recoverable_healed += 1
                if retries == 0 and status == "resolved":
                    first_attempt_heals += 1
                heal_latencies_ms.append(heal_ms)
                confidences.append(confidence)
            else:
                irrecoverable_total += 1
                alerts = list_alerts()
                has_alert = any(a.get("event_type") == "needs_human_review" for a in alerts)
                if status == "needs_human_review" and confidence == 0.0 and has_alert:
                    irrecoverable_flagged += 1

            drift_results.append(
                {
                    "source": src,
                    "drift_type": drift.value,
                    "expected_recoverable": expected_recoverable,
                    "outcome": status,
                    "quarantined": quarantined,
                    "heal_status": status,
                    "replayed": replayed,
                    "auto_adapted_repeat": auto_adapted,
                    "retries": retries,
                    "confidence": confidence,
                    "heal_latency_ms": round(heal_ms, 1),
                    "cache_latency_ms": round(cache_ms, 1) if cache_ms is not None else None,
                }
            )

    # 3. Guardrail & Edge-Case Suite
    clear_dlq()
    clear_adapters()
    clear_alerts()

    guardrail_checks: list[dict[str, Any]] = []

    # 3a. Missing / invalid HMAC
    r_no_sig = client.post("/api/v1/webhooks/shopify", json=get_base_payload("shopify"))
    guardrail_checks.append({"check": "missing_hmac_rejected_401", "passed": r_no_sig.status_code == 401})

    r_bad_sig, _ = _send_signed(client, "shopify", get_base_payload("shopify"), secret="wrong-secret")
    guardrail_checks.append({"check": "invalid_hmac_rejected_401", "passed": r_bad_sig.status_code == 401})

    # 3b. Unknown source
    r_unk, _ = _send_signed(client, "unknown_vendor", {"a": 1})
    guardrail_checks.append({"check": "unknown_source_rejected_404", "passed": r_unk.status_code == 404})

    # 3c. Malformed JSON quarantined cleanly
    bad_body = b"{invalid-json:"
    sig_bad = generate_hmac_signature(bad_body, DEFAULT_HMAC_SECRET)
    r_mal = client.post(
        "/api/v1/webhooks/shopify",
        content=bad_body,
        headers={"Content-Type": "application/json", "X-Signature-256": sig_bad},
    )
    guardrail_checks.append({"check": "malformed_json_quarantined_202", "passed": r_mal.status_code == 202})

    # 3d. AST security scanner blocks dangerous constructs
    malicious_samples = [
        ("ast_block_eval", "def adapt_payload(d):\n    eval('1+1')\n    return d"),
        ("ast_block_open", "def adapt_payload(d):\n    open('/etc/passwd')\n    return d"),
        ("ast_block_dunder", "def adapt_payload(d):\n    return ().__class__.__bases__[0].__subclasses__()"),
        ("ast_block_import_os", "import os\ndef adapt_payload(d):\n    return d"),
    ]
    for name, code in malicious_samples:
        is_safe, _ = validate_code_security(code)
        guardrail_checks.append({"check": name, "passed": is_safe is False})

    # 3e. Sandbox infinite-loop timeout enforcement
    t0 = time.perf_counter()
    timeout_res = execute_adapter_in_sandbox(
        "def adapt_payload(d):\n    while True:\n        pass\n    return d",
        {"x": 1},
        timeout_seconds=1.0,
    )
    timeout_ms = (time.perf_counter() - t0) * 1000.0
    guardrail_checks.append(
        {
            "check": "sandbox_timeout_enforced",
            "passed": (not timeout_res.success) and ("timed out" in (timeout_res.error or "").lower()),
            "elapsed_ms": round(timeout_ms, 1),
        }
    )

    # 3f. Canary promotion (3 successes -> active) & circuit breaker (failure -> degraded + alert)
    clear_adapters()
    clear_alerts()
    register_adapter("shopify", "def adapt_payload(d): return d", confidence_score=0.98, canary_target=3)
    for _ in range(3):
        record_adapter_outcome("shopify", success=True)
    canary_promoted = (get_adapter("shopify") or {}).get("status") == "active"
    guardrail_checks.append({"check": "canary_promotion_to_active", "passed": canary_promoted})

    record_adapter_outcome("shopify", success=False)
    cb_degraded = get_adapter("shopify") is None and any(
        a.get("event_type") == "circuit_breaker_tripped" for a in list_alerts()
    )
    guardrail_checks.append({"check": "circuit_breaker_degraded_and_alert", "passed": cb_degraded})

    avg_heal_ms = statistics.mean(heal_latencies_ms) if heal_latencies_ms else 0.0
    avg_cache_ms = statistics.mean(cached_adapt_latencies_ms) if cached_adapt_latencies_ms else 0.0
    speedup = (avg_heal_ms / avg_cache_ms) if avg_cache_ms > 0 else 0.0

    summary = {
        "recoverable_scenarios": f"{recoverable_healed}/{recoverable_total}",
        "recoverable_success_rate_pct": round(100.0 * recoverable_healed / recoverable_total, 1),
        "direct_accepted_schema_tolerant": direct_accepted_count,
        "agent_healed_scenarios": f"{quarantined_recoverable_healed}/{quarantined_recoverable_total}",
        "first_attempt_agent_heal_rate_pct": round(100.0 * first_attempt_heals / quarantined_recoverable_total, 1) if quarantined_recoverable_total else 0.0,
        "irrecoverable_escalation_rate_pct": round(100.0 * irrecoverable_flagged / irrecoverable_total, 1),
        "irrecoverable_scenarios": f"{irrecoverable_flagged}/{irrecoverable_total}",
        "avg_confidence_healed": round(statistics.mean(confidences), 3) if confidences else 0.0,
        "min_confidence_healed": min(confidences) if confidences else 0.0,
        "max_confidence_healed": max(confidences) if confidences else 0.0,
        "avg_baseline_accept_ms": round(statistics.mean(baseline_accept_latencies_ms), 2),
        "avg_agent_heal_ms": round(avg_heal_ms, 1),
        "avg_cached_autoadapt_ms": round(avg_cache_ms, 1),
        "cache_vs_agent_speedup_x": round(speedup, 1),
        "guardrail_checks_passed": f"{sum(1 for g in guardrail_checks if g['passed'])}/{len(guardrail_checks)}",
        "drift_results": drift_results,
        "guardrail_checks": guardrail_checks,
    }

    clear_dlq()
    clear_adapters()
    clear_alerts()
    return summary


if __name__ == "__main__":
    results = run_evaluation()
    print(json.dumps(results, indent=2))
