# ContractHealer: Autonomous Webhook & Schema-Drift Adapter
**Team `_n8n_`** — Aarpan Lohora & Ishika Jain | Course: Agentic AI (AI-IA) | Date: December 3, 2026

---

## 1. Problem Statement
Modern backend services depend on asynchronous third-party webhooks (e.g., Stripe payments, Shopify customer/order events) for critical downstream workflows. When upstream providers alter JSON payload contracts without notice—renaming keys (`customer_id` → `user_identifier`), nesting or flattening objects, changing primitive types (`total_orders: "-15"`), or violating numeric constraints—strict schema validators break. Traditional systems either crash with HTTP 500s (causing providers to disable webhook delivery) or silently drop events, forcing engineers into manual log triage, bespoke adapter patches, and manual dead-letter replay. **ContractHealer** autonomously intercepts schema drift at the webhook boundary, quarantines failing events safely, synthesizes and sandbox-verifies Python adapters via a LangGraph agent, replays healed payloads, and caches verified adapters for real-time zero-touch adaptation on subsequent traffic.

---

## 2. System Architecture & Workflow

```mermaid
flowchart TD
    W["Third-Party Webhooks / n8n Orchestrator (Shopify / Stripe)"] --> GW["FastAPI Gateway (/api/v1/webhooks/{source})<br/>HMAC-SHA256 Auth + Pydantic v2 Validation"]
    GW -->|Valid Payload| OK["Downstream Processing (200 OK)"]
    GW -->|ValidationError: Check Cache| AC{"Adapter Registry Cache<br/>(source:topic / source#sig / source)"}
    AC -->|Cache Hit + Sandbox Valid| OK2["Auto-Adapted Replay (200 OK, auto_adapted=true)<br/>Canary Promotion (3 hits -> active)"]
    AC -->|Cache Failure| CB["Circuit Breaker -> Degraded + CRITICAL Alert"]
    AC -->|Cache Miss| DLQ["SQLite Dead-Letter Queue (202 Accepted, pending)"]
    DLQ -->|"Single / Batch Heal / n8n 1m Worker"| LG
    subgraph LG["LangGraph Healing Agent (Max 3 Attempts)"]
        P["1. Perceive<br/>Recursive JSON Schema Diff"] --> PL["2. Plan<br/>Typed Directives + Retry Feedback"]
        PL --> ACT["3. Act<br/>Synthesize adapt_payload(data)"]
        ACT --> SB["4. Sandbox<br/>AST Scan + Isolated Subprocess (3s Timeout)<br/>Pydantic & Baseline Regression Check"]
        SB --> RF{"5. Reflect<br/>Graded Confidence & Routing"}
        RF -->|"Retry (< 3 & Recoverable)"| PL
    end
    RF -->|"Success (0.72–1.00)"| REG["Persist Adapter (canary) + Auto-Replay -> DLQ resolved"]
    RF -->|"Irrecoverable / Exhausted (0.0)"| ESC["DLQ needs_human_review + CRITICAL Alert (Slack/Audit)"]
```

**Core Components:**
- **Webhook Gateway & Registry** ([webhooks.py](file:///Users/ishikajain/Projects/Web-Apps/ContractHealer/app/api/webhooks.py), [adapter_registry.py](file:///Users/ishikajain/Projects/Web-Apps/ContractHealer/app/core/adapter_registry.py)): Verifies `X-Signature-256` / `X-Hub-Signature-256` in constant time, validates against Pydantic v2 models (`ShopifyCustomerPayload`, `StripePaymentEvent`), and resolves cached adapters hierarchically (`source:topic` → `source#structural_sig` → `source`).
- **n8n Orchestration** ([workflows/](file:///Users/ishikajain/Projects/Web-Apps/ContractHealer/workflows)): `contract_healer_webhook_orchestrator.json` handles live/simulated HMAC-signed ingestion, healing, and Slack escalation; `contract_healer_dlq_batch_worker.json` polls pending DLQ items every minute.
- **Streamlit Control Center** ([dashboard.py](file:///Users/ishikajain/Projects/Web-Apps/ContractHealer/dashboard.py)): Live DLQ inspection, agent reasoning trace viewer, adapter lifecycle monitoring, alert triage, and interactive drift simulation.

---

## 3. Guardrails and Evaluations

| Layer | Guardrail / Safety Mechanism | Failure & Edge-Case Handling |
| :--- | :--- | :--- |
| **Ingress Security** | Constant-time HMAC-SHA256 verification (`hmac.compare_digest`) + source allowlist | Missing/invalid signatures return `401 Unauthorized`; unknown vendors return `404`; malformed JSON is safely quarantined (`202`) rather than dropped. |
| **Static Code Gate** | Pre-execution `ASTSecurityScanner` (`app/sandbox/executor.py`) | Blocks syntax errors, forbidden calls (`eval`, `exec`, `open`, `compile`, `getattr`), dunder escapes (`__subclasses__`, `__globals__`, `__mro__`), and non-whitelisted imports (`os`, `sys`, `subprocess`). |
| **Runtime Isolation** | Ephemeral Python subprocess with restricted `__builtins__`, POSIX `RLIMIT_CPU`/`RLIMIT_FSIZE`, JSON-only stdin/stdout, and `3.0s` hard timeout | Infinite loops (`while True`) and runtime exceptions exit cleanly with diagnostic feedback fed back into the agent's `Plan` node. |
| **Semantic & Regression** | Target Pydantic v2 re-validation + baseline valid-payload regression check + irrecoverable-field guard | Prevents fabricated defaults when critical objects (e.g. Stripe `data`) are missing; caps retries at 3 (with immediate early exit on irrecoverable drift) and marks `needs_human_review` (`confidence=0.0`). |
| **Production Rollout** | Canary lifecycle (`canary_target=3`) + Circuit Breaker + Slack/Audit Alerting | Newly cached adapters start in `canary` and promote to `active` after 3 live successes; any live validation failure trips the circuit breaker to `degraded` and dispatches a `CRITICAL` alert. |

---

## 4. Test Set Coverage
- **Automated Pytest Suite (`58/58` tests across 9 modules)**:
  - `test_phase1.py` (9 tests): Health check, HMAC rejection, unknown source, valid/invalid Shopify & Stripe ingestion, DLQ APIs.
  - `test_phase2.py` (9 tests): Sandbox execution, unauthorized import block, infinite-loop timeout, Pydantic validation, Perceive/Plan/Act/Reflect nodes, retry exhaustion.
  - `test_phase3.py` (6 tests): Adapter cache registry, single & batch DLQ healing, replay, and live auto-adaptation.
  - `test_simulator.py` (6 tests): Canonical base validation and all 7 drift mutations across Shopify & Stripe + simulator endpoints.
  - `test_agent_intelligence.py` (4 tests) & `test_agent_improvisations.py` (5 tests): Recursive diffing, retry-feedback planning, rich reasoning traces, graded confidence tiers, irrecoverable early-exit (including missing Stripe `data` non-fabrication), baseline regression safety, and SQLite persistence.
  - `test_e2e_scenarios.py` (8 tests): End-to-end rename, nested move, type coercion, multi-drift, irrecoverable escalation, and mixed-batch healing.
  - `test_ten_out_of_ten.py` (6 tests) & `test_twenty_out_of_twenty.py` (5 tests): Recursive `$defs/$ref` dereferencing, AST exploit blocking, canary auto-promotion, circuit breaker tripping, multi-topic isolation, structural fingerprint disambiguation, and incident alerting.
- **Benchmark Suite (`evaluate.py`)**: 14 end-to-end simulator drift scenarios (7 drift categories × 2 vendors) + 11 guardrail/edge-case assertions.

---

## 5. Evaluation Metrics & Results

| Metric | Measured Result |
| :--- | :--- |
| **Pytest Suite Pass Rate** | **58 / 58 (100.0%)** |
| **Recoverable Drift Success Rate** | **12 / 12 (100.0%)** (`1` schema-default direct accept + `11` agent-healed) |
| **First-Attempt Agent Heal Rate** | **11 / 11 (100.0%)** (0 retries needed on recoverable drifts; mean confidence **1.0**) |
| **Irrecoverable Escalation Accuracy** | **2 / 2 (100.0%)** (`needs_human_review`, confidence `0.0`, `CRITICAL` alert dispatched) |
| **Guardrail & Edge-Case Checks** | **11 / 11 (100.0%)** (HMAC, malformed JSON, 4 AST exploits, 1s timeout, canary, circuit breaker) |
| **Baseline Valid Webhook Latency** | **25.11 ms** |
| **First-Time Agent Heal + Sandbox Latency** | **4,123.6 ms** (4.12 s) |
| **Cached Auto-Adaptation Latency** | **39.8 ms** (**103.6x faster** than full agent healing) |

| Source | Drift Scenario | Outcome | Quarantined | Replayed / Auto-Adapted | Confidence | Heal / Ingest (ms) | Cached Repeat (ms) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Shopify | `rename_field` | `resolved` | Yes | Yes / Yes | 1.0 | 4,619.2 | 40.8 |
| Shopify | `nest_field` | `resolved` | Yes | Yes / Yes | 1.0 | 4,095.5 | 39.0 |
| Shopify | `type_mismatch` | `resolved` | Yes | Yes / Yes | 1.0 | 4,050.5 | 38.9 |
| Shopify | `missing_optional` | `accepted_directly` | No (`200 OK`) | N/A (Pydantic defaults) | 1.0 | 2.3 | — |
| Shopify | `missing_required` | `needs_human_review` | Yes | No / No (`CRITICAL` alert) | 0.0 | 4,161.3 | — |
| Shopify | `multiple_drifts` | `resolved` | Yes | Yes / Yes | 1.0 | 4,094.4 | 40.8 |
| Shopify | `nested_structure_change` | `resolved` | Yes | Yes / Yes | 1.0 | 4,060.0 | 34.8 |
| Stripe | `rename_field` | `resolved` | Yes | Yes / Yes | 1.0 | 3,871.0 | 41.8 |
| Stripe | `nest_field` | `resolved` | Yes | Yes / Yes | 1.0 | 4,326.7 | 40.2 |
| Stripe | `type_mismatch` | `resolved` | Yes | Yes / Yes | 1.0 | 4,027.6 | 40.6 |
| Stripe | `missing_optional` | `resolved` | Yes | Yes / Yes | 1.0 | 4,232.7 | 40.4 |
| Stripe | `missing_required` | `needs_human_review` | Yes | No / No (`CRITICAL` alert) | 0.0 | 4,027.2 | — |
| Stripe | `multiple_drifts` | `resolved` | Yes | Yes / Yes | 1.0 | 3,992.2 | 40.5 |
| Stripe | `nested_structure_change` | `resolved` | Yes | Yes / Yes | 1.0 | 3,990.1 | 39.9 |

---

## 6. Team Contributions (Team `_n8n_`)
Both team members collaborated equally across system design, implementation, testing, and documentation:
- **Aarpan Lohora** *(Co-Lead — Equal Contribution)*: Webhook Gateway & Security (`app/api/`, `app/core/security.py`), SQLite Dead-Letter Queue & Persistence (`app/db/dlq.py`), Drift Simulator Engine (`app/simulator/`), n8n Workflow Exports (`workflows/`), and Phase 1/3 & E2E integration testing.
- **Ishika Jain** *(Co-Lead — Equal Contribution)*: LangGraph Healing Agent & Schema Diff Engine (`app/agent/`), AST Scanner & Subprocess Sandbox (`app/sandbox/`), Hierarchical Adapter Registry / Canary & Circuit Breaker (`app/core/adapter_registry.py`, `app/core/alerting.py`), Streamlit Control Center (`dashboard.py`), and evaluation benchmarking (`evaluate.py`).
