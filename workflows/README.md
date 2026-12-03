# ContractHealer n8n Workflows

Importable n8n workflow definitions integrating with the ContractHealer FastAPI gateway, SQLite Dead-Letter Queue (DLQ), LangGraph healing agent, and Drift Simulator.

## Included Workflows

1. **[`contract_healer_webhook_orchestrator.json`](./contract_healer_webhook_orchestrator.json)** — **Webhook Gateway & Autonomous Healing Pipeline**
   - **Two entry points**:
     - **Manual Simulator Test**: Generates a drifted payload via `POST /api/v1/simulator/generate` (defaults to `shopify` / `rename_field`).
     - **Incoming Third-Party Webhook**: Exposes `POST /webhook/contract-healer/:source` (`shopify` or `stripe`).
   - **HMAC-SHA256 Signing**: Serializes the JSON payload (`raw_body`), computes `SHA256` HMAC using the native n8n `Crypto` node, and sends `X-Signature-256: sha256=<hex>` to `POST /api/v1/webhooks/{source}`.
   - **Routing**:
     - `status == "accepted"` (`200 OK`): Splits clean schema passes from real-time cache hits (`auto_adapted: true`).
     - `status == "quarantined"` (`202 Accepted`): Calls `POST /api/v1/dlq/{dlq_id}/heal` to invoke the LangGraph agent (`Perceive -> Plan -> Act -> Sandbox -> Reflect`).
       - If `resolved`: Fetches `GET /api/v1/adapters` and outputs the healed payload, confidence score, and synthesized Python adapter.
       - If `needs_human_review`: Fetches `GET /api/v1/alerts` and formats a `CRITICAL` escalation payload (with an optional disabled Slack HTTP node ready to enable).

2. **[`contract_healer_dlq_batch_worker.json`](./contract_healer_dlq_batch_worker.json)** — **Scheduled DLQ Batch Healer & Incident Monitor**
   - Polls `GET /api/v1/dlq?status_filter=pending&limit=10` every 1 minute (or on manual run).
   - If pending items exist (`count > 0`), triggers `POST /api/v1/dlq/heal-pending?limit=10`.
   - If any items require human intervention (`needs_human_review_count > 0`), retrieves `GET /api/v1/alerts` and prepares an escalation summary.

## How to Import & Run

1. Start ContractHealer locally:
   ```bash
   cd ContractHealer
   source .venv/bin/activate
   uvicorn app.main:app --reload --port 8000
   ```
2. Open n8n → **Workflows** → **Import from File...** and select either JSON file in `workflows/`.
3. **Configuration check**:
   - **Base URL**: Default is `http://localhost:8000`. If n8n runs inside Docker while ContractHealer runs on your host machine, update `base_url` in `Simulator Test Config` / `Normalize Live Webhook` / `Worker Config` to `http://host.docker.internal:8000`.
   - **HMAC Secret**: Default is `super-secret-contract-healer-key` (matching `DEFAULT_HMAC_SECRET` in `app/config.py`). Update `hmac_secret` if you customized `SHOPIFY_WEBHOOK_SECRET` or `STRIPE_WEBHOOK_SECRET`.
   - **Slack Alerts (optional)**: Enable the final Slack HTTP Request node and replace its placeholder URL with your Slack Incoming Webhook URL.
4. Click **Execute Workflow** on `ContractHealer — Webhook Gateway & Autonomous Healing Pipeline` to run the end-to-end simulator drift → quarantine → LangGraph heal → adapter cache flow.
