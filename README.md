# ContractHealer 🩺⚡

> **Autonomous Webhook & Third-Party API Schema-Drift Adapter**

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com)
[![Pydantic v2](https://img.shields.io/badge/Pydantic-v2.8+-e92063.svg)](https://docs.pydantic.dev/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agentic_Workflow-orange.svg)](https://langchain-ai.github.io/langgraph/)
[![Streamlit](https://img.shields.io/badge/Streamlit-Dashboard-FF4B4B.svg)](https://streamlit.io/)
[![SQLite](https://img.shields.io/badge/SQLite-DLQ_Storage-003B57.svg)](https://www.sqlite.org/)
[![Tests](https://img.shields.io/badge/tests-58%20passed-brightgreen.svg)]()

ContractHealer intercepts incoming third-party webhooks (Stripe, Shopify, CRMs, etc.), validates incoming payloads against strict Pydantic v2 schemas, and safely quarantines schema-drifted payloads into a SQLite Dead-Letter Queue (DLQ). An autonomous LangGraph agent then analyzes the failure, formulates a transformation plan, synthesizes a Python adapter function, verifies it in an isolated sandbox with self-correction (up to 3 attempts), automatically replays the healed payload, and caches working adapters for real-time zero-touch adaptation on subsequent webhooks.

---

## Problem Statement

Modern backend services depend heavily on asynchronous third-party webhooks for mission-critical operations like payment settlement, order fulfillment, and user synchronization. When upstream providers alter their JSON schemas without warning (renaming attributes, changing types, or moving fields into nested objects):
1. **Validation Breaks**: Downstream validation crashes or rejects incoming data.
2. **Webhooks are Lost or Stuck**: Traditional architectures either discard the payload or fail with HTTP 500s, prompting providers to disable webhook delivery.
3. **Engineering Overhead**: Engineers must stop ongoing work to triage validation logs, write bespoke data mappings, and manually re-dispatch dropped events.

**ContractHealer autonomously bridges schema drift in real time, preventing broken integrations without human intervention.**

---

## Key Features

- **FastAPI Webhook Gateway**: High-throughput receiver with constant-time HMAC-SHA256 signature verification.
- **Strict Pydantic v2 Contracts**: Evaluates incoming payloads against flat and deeply nested schemas.
- **SQLite Dead-Letter Queue (DLQ)**: Quarantines invalid or drifted webhooks with status `pending`, preserving raw payload data, validation diagnostics, and timestamps.
- **Autonomous LangGraph Agent**: Executes a 5-stage cognitive cycle (**Perceive $\rightarrow$ Plan $\rightarrow$ Act $\rightarrow$ Sandbox $\rightarrow$ Reflect**).
- **Subprocess-Isolated Sandbox**: Safely tests generated Python adapters inside isolated ephemeral subprocesses with restricted builtins, strict module whitelisting, and a 3-second hard timeout.
- **Iterative Self-Correction**: Automatically feeds sandbox execution and validation errors back to the agent for targeted fixes (up to 3 retries).
- **Safety Boundary & Incident Alerting**: Irrecoverable payloads (e.g. permanently missing required data) are safely capped and flagged as `needs_human_review`, immediately firing automated Slack/webhook incident alerts.
- **Automatic Payload Replay**: Upon successful healing, immediately dispatches the normalized payload through normal downstream processing.
- **Hierarchical & Multi-Topic Adapter Registry**: Caches verified adapters with multi-topic and structural payload fingerprint isolation (`source:topic` and `source#signature`), preventing collisions across different event types. Includes canary progression and automated circuit-breaker protection.
- **Comprehensive Drift Simulator**: Built-in mutation generator simulating 7 real-world drift patterns across Shopify and Stripe.
- **Interactive Streamlit Control Center**: Full visual dashboard for DLQ management, agent reasoning trace inspection, incident alert triage, and manual simulation.

---

## Architecture Overview

```
                                  +----------------------------------------------+
                                  |            Third-Party Webhook               |
                                  |              (Stripe / Shopify)              |
                                  +----------------------------------------------+
                                                         |
                                                         v
                                  +----------------------------------------------+
                                  |               FastAPI Gateway                |
                                  |       • Constant-time HMAC Verification       |
                                  |       • In-Memory Adapter Cache Check        |
                                  +----------------------------------------------+
                                       |                                    |
                            [Valid or Auto-Adapted]               [Schema Drift Detected]
                                       |                                    |
                                       v                                    v
                        +----------------------------+       +----------------------------+
                        |   Downstream Processing    |       | SQLite Dead-Letter Queue   |
                        |      (200 OK Accepted)     |       |   (202 Accepted Quarantine)|
                        +----------------------------+       +----------------------------+
                                                                            |
                                                                            v
                                                             +----------------------------+
                                                             |   LangGraph Agent Core     |
                                                             |  1. Perceive (Diff Tree)   |
                                                             |  2. Plan (Directives)      |
                                                             |  3. Act (Code Gen)         |
                                                             +----------------------------+
                                                                            |
                                                                            v
                                                             +----------------------------+
                                                             | Ephemeral Subprocess       |
                                                             | Sandbox (3s Timeout)       |
                                                             +----------------------------+
                                                                            |
                                                                            v
                                                             +----------------------------+
                                                             | Reflect & Self-Correction  |
                                                             | (Pass or Retry up to 3x)   |
                                                             +----------------------------+
                                                                      |          |
                                                         [Success] ---+          +--- [Exhausted]
                                                             |                          |
                                                             v                          v
                                              +----------------------------+   +----------------------------+
                                              | • Cache Adapter in Memory  |   | • Status: Needs Human Rev  |
                                              | • Auto-Replay Payload      |   | • Confidence = 0.0         |
                                              | • Status: Resolved         |   +----------------------------+
                                              +----------------------------+
```

---

## Tech Stack

- **Language**: Python 3.12+
- **API Framework**: FastAPI, Uvicorn, Starlette
- **Data Validation & Schemas**: Pydantic v2
- **Agent Framework**: LangGraph, LangChain Core
- **LLM Integrations**: OpenAI (`gpt-4o-mini`), Google Gemini (`gemini-2.5-flash`), with an intelligent deterministic Heuristic Drift Engine for offline execution
- **Database**: SQLite
- **Dashboard**: Streamlit, Pandas
- **Testing**: Pytest, HTTPX

---

## Project Structure

```text
ContractHealer/
├── .env.example               # Template environment configuration
├── requirements.txt           # Project dependencies
├── contract_healer.db         # SQLite DLQ database
├── dashboard.py               # Streamlit Control Center Dashboard
├── app/
│   ├── __init__.py
│   ├── main.py                # FastAPI app initialization, routes & lifespans
│   ├── config.py              # Environment settings, DB path & HMAC secrets
│   ├── api/
│   │   ├── __init__.py
│   │   ├── webhooks.py        # POST /api/v1/webhooks/{source}, DLQ & Adapter APIs
│   │   └── simulator.py       # POST /api/v1/simulator/generate & discovery APIs
│   ├── core/
│   │   ├── __init__.py
│   │   ├── security.py        # Constant-time HMAC-SHA256 signature verification
│   │   ├── registry.py        # Source-to-model & secret registry
│   │   └── adapter_registry.py# In-memory cached adapter storage
│   ├── db/
│   │   ├── __init__.py
│   │   └── dlq.py             # SQLite Dead-Letter Queue persistence & migrations
│   ├── models/
│   │   ├── __init__.py
│   │   ├── shopify.py         # Simple schema (Shopify customer payload)
│   │   └── stripe.py          # Nested schema (Stripe payment event)
│   ├── agent/                 # LangGraph Autonomous Schema-Drift Healer
│   │   ├── __init__.py
│   │   ├── state.py           # AgentState TypedDict
│   │   ├── schema_analyzer.py # Deep recursive schema diffing & planning engine
│   │   ├── llm.py             # LLM provider / Heuristic drift engine
│   │   ├── nodes.py           # Perceive, Plan, Act, Sandbox, Reflect nodes
│   │   ├── graph.py           # LangGraph StateGraph & conditional routing
│   │   └── runner.py          # run_healing_agent(...) entry point
│   ├── sandbox/               # Isolated Subprocess Sandbox Engine
│   │   ├── __init__.py
│   │   └── executor.py        # Subprocess execution with safe imports & timeouts
│   ├── services/              # Healing & Replay Services
│   │   ├── __init__.py
│   │   └── healer_service.py  # DLQ item healing orchestration & payload replay
│   └── simulator/             # Schema Drift Simulator Engine
│       ├── __init__.py
│       └── drift_simulator.py # Deterministic mutation engine across 7 drift categories
└── tests/
    ├── __init__.py
    ├── test_phase1.py         # Pytest suite for Phase 1 (Gateway & DLQ)
    ├── test_phase2.py         # Pytest suite for Phase 2 (LangGraph Agent & Sandbox)
    ├── test_phase3.py         # Pytest suite for Phase 3 (Integration & Replay)
    ├── test_e2e_scenarios.py  # Production E2E test scenarios suite
    ├── test_simulator.py      # Simulator unit tests
    ├── test_agent_intelligence.py # Deep diffing & reasoning trace tests
    ├── send_webhooks.py       # Interactive webhook simulation CLI
    ├── demo_agent.py          # Interactive agent healing demonstration CLI
    ├── demo_full_flow.py      # Complete end-to-end integration demonstration CLI
    └── run_drift_simulator.py # Interactive CLI for drift generation & dispatch
```

---

## How to Run the Project

### 1. Environment Setup

```bash
cd ContractHealer

# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Environment (Optional)

```bash
cp .env.example .env
# Optional: Set OPENAI_API_KEY or GEMINI_API_KEY for live LLM execution.
# If omitted, ContractHealer seamlessly uses its built-in heuristic engine.
```

### 3. Start the FastAPI Webhook Gateway

```bash
uvicorn app.main:app --reload --port 8000
```
- API Docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

### 4. Start the Streamlit Dashboard

In another terminal:
```bash
streamlit run dashboard.py
```
- Control Center: `http://localhost:8501`

### 5. Deploy Online

- **Option A — Streamlit Community Cloud (Fastest, Free)**:
  1. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
  2. Select repository `ishikajain-234/ContractHealer`, branch `main`, and main file path `dashboard.py`.
  3. Click **Deploy** (`dashboard.py` automatically runs in Standalone Mode using its built-in SQLite + LangGraph engine).
- **Option B — Render / Docker (Full FastAPI + Streamlit Stack)**:
  1. Included `Dockerfile`, `start.sh`, and `render.yaml` run both FastAPI (`:8000`) and Streamlit (`$PORT`) in one container.
  2. On [Render](https://render.com), choose **New → Blueprint** and point to `ishikajain-234/ContractHealer`.

### 6. Run Automated Tests

Execute the comprehensive test suite (58 unit and integration tests):
```bash
pytest -v
```

Execute the quantitative evaluation benchmark (14 drift scenarios + 11 guardrail checks):
```bash
python evaluate.py
```

---

## How to Demonstrate the Full Flow

You can run the end-to-end success story automatically using the demonstration script:

```bash
python tests/demo_full_flow.py
```

### Step-by-Step Manual Demonstration

> **Prerequisite**: Ensure the FastAPI server (`uvicorn app.main:app --reload --port 8000`) is running in a separate terminal before executing the commands below.

1. **Send a Drifted Webhook**:
   Upstream Shopify renames `customer_id` to `user_identifier` and passes `total_orders: "12"` as a string:
   ```bash
   python tests/run_drift_simulator.py --source shopify --drift rename_field --send
   ```
2. **Observe DLQ Quarantine**:
   The gateway rejects the drifted payload against the Pydantic schema, stores it in SQLite, and returns `HTTP 202 Accepted` with a `dlq_id` (printed as `DLQ Record ID`).
3. **Trigger Autonomous Healing**:
   Trigger healing via API (using the `DLQ Record ID` printed above, without `< >` angle brackets) or via the Streamlit dashboard:
   ```bash
   # Option A: Heal a specific DLQ record
   DLQ_ID="paste-dlq-id-here"
   curl -X POST "http://localhost:8000/api/v1/dlq/${DLQ_ID}/heal"

   # Option B: Heal all pending DLQ items without needing an ID
   curl -X POST "http://localhost:8000/api/v1/dlq/heal-pending"
   ```
4. **Inspect Resolution & Replay**:
   - The LangGraph agent diagnoses the rename, synthesizes `def adapt_payload(data: dict) -> dict:`, and validates the result in the sandbox.
   - The DLQ record transitions to `resolved`.
   - The healed payload is automatically replayed through normal downstream processing.
   - The working adapter is cached in memory.
5. **Send the Same Drifted Webhook Again**:
   Dispatch an identical drifted payload:
   ```bash
   python tests/run_drift_simulator.py --source shopify --drift rename_field --send
   ```
   **Outcome**: The gateway identifies the cached adapter, applies it in real time, and responds with `HTTP 200 OK` (`auto_adapted: true`) with **zero human intervention and zero downtime**!

---

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/webhooks/{source_name}` | Receives, HMAC-verifies, and validates webhooks. Auto-adapts via cached adapters or quarantines drift to DLQ (`202`). |
| `GET` | `/api/v1/dlq` | Lists all DLQ items (supports `?status_filter=pending`). |
| `GET` | `/api/v1/dlq/{id}` | Fetches detailed DLQ record by ID. |
| `POST` | `/api/v1/dlq/{id}/heal` | Manually triggers agent healing and auto-replay for a specific DLQ item. |
| `POST` | `/api/v1/dlq/heal-pending` | Batch-heals all pending DLQ items (supports `?limit=10`). |
| `GET` | `/api/v1/adapters` | Lists currently cached adapters in memory. |
| `GET` | `/api/v1/alerts` | Lists operational incident alerts (human-in-the-loop triggers, circuit breakers). |
| `DELETE` | `/api/v1/alerts` | Clears alert audit log. |
| `POST` | `/api/v1/simulator/generate` | Generates a mutated payload for testing schema drift. |
| `GET` | `/api/v1/simulator/types` | Lists supported drift mutation types. |
| `GET` | `/api/v1/simulator/examples/{source}` | Returns all drift variations for a given source. |
| `GET` | `/health` | Service health check. |

---

## Agent Workflow

The LangGraph agent follows an iterative 5-node cognitive architecture:

1. **Perceive**:
   - Recursively compares the incoming raw payload against the target Pydantic JSON schema.
   - Categorizes structural differences into: `renamed_fields`, `moved_fields`, `type_mismatches`, `nested_structure_changes`, and `missing_required`.
2. **Plan**:
   - Compiles an actionable sequence of transformation directives (`[RENAME]`, `[MOVE]`, `[CONVERT_TYPE]`, `[RESTRUCTURE_NESTED]`, `[DEFAULT]`).
   - If retrying, explicitly incorporates the previous sandbox failure message (`[FIX_PREVIOUS_FAILURE]`).
3. **Act (Code Generation)**:
   - Synthesizes clean, readable, defensive Python code:
     ```python
     def adapt_payload(data: dict) -> dict:
         import copy
         adapted = copy.deepcopy(data)
         ...
         return adapted
     ```
4. **Sandbox Execution**:
   - Executes the code inside an isolated subprocess with a restricted built-in environment and strict 3.0-second timeout.
   - Tests the resulting dictionary against the target Pydantic model (`model.model_validate(...)`).
5. **Reflect & Self-Correction**:
   - **On Pass**: Calculates a graded confidence score (Tier 1: `0.95–1.00`, Tier 2: `0.80–0.94`, Tier 3: `0.60–0.79`), updates SQLite DLQ status to `resolved`, and triggers payload replay.
   - **On Failure**: Increments retry count and routes back to **Plan** with error diagnostics.
   - **On Max Retries (3 Attempts)**: Sets status to `needs_human_review` with confidence `0.0` as a safety boundary.

---

## Team & Course Information

- **Course**: Agentic AI (AI-IA)
- **Team Name**: `_n8n_`
- **Team Contributions (Equal 50% / 50% Co-Lead Split)**:
  - **Aarpan Lohora (50%)**: FastAPI Webhook Gateway & Pydantic contract models (`app/api/`, `app/models/`), HMAC-SHA256 verification (`app/core/security.py`), SQLite DLQ & replay orchestration (`app/db/dlq.py`, `app/services/healer_service.py`), 7-category Drift Simulator (`app/simulator/`), n8n workflow exports (`workflows/`), and Phase 1/3 & E2E tests.
  - **Ishika Jain (50%)**: LangGraph 5-node healing agent & recursive schema analyzer (`app/agent/`), AST security scanner & isolated subprocess sandbox (`app/sandbox/`), Hierarchical Adapter Registry, canary/circuit-breaker alerting (`app/core/adapter_registry.py`, `app/core/alerting.py`), Streamlit Control Center (`dashboard.py`), and evaluation benchmark & report (`evaluate.py`, `docs/`).

---

## Future Improvements

- **Persistent Adapter Store**: Back the in-memory adapter cache with Redis or PostgreSQL for multi-instance distributed deployments.
- **Semantic Field Embeddings**: Integrate vector embeddings (e.g. text-embedding-3-small) to automatically resolve non-obvious multilingual or domain-specific field renamings.
- **Schema Versioning**: Support multi-version webhook endpoints (e.g. Stripe `2024-04-10` vs `2026-10-01`) with automatic schema version detection.
- **Alert Notifications**: Integrate Slack / PagerDuty webhooks when an item is flagged for `needs_human_review`.
