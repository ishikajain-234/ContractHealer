import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI
from app.api.simulator import router as simulator_router
from app.api.webhooks import router as webhooks_router
from app.config import DB_PATH
from app.db.dlq import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("contract_healer")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: initialize database schemas on startup."""
    logger.info("Initializing ContractHealer database at %s", DB_PATH)
    init_db(DB_PATH)
    logger.info("ContractHealer ready to accept webhooks.")
    yield


app = FastAPI(
    title="ContractHealer",
    description="Autonomous Webhook & Third-Party API Schema-Drift Adapter",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(webhooks_router)
app.include_router(simulator_router)


@app.get("/health", tags=["system"])
def health_check() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok", "service": "ContractHealer"}


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    """Root info endpoint."""
    return {
        "service": "ContractHealer",
        "description": "Autonomous Webhook & Schema-Drift Adapter",
        "docs": "/docs",
        "health": "/health",
        "webhooks_endpoint": "/api/v1/webhooks/{source_name}",
        "dlq_endpoint": "/api/v1/dlq",
        "dlq_heal_item_endpoint": "/api/v1/dlq/{dlq_id}/heal",
        "dlq_heal_pending_endpoint": "/api/v1/dlq/heal-pending",
        "adapters_endpoint": "/api/v1/adapters",
        "alerts_endpoint": "/api/v1/alerts",
        "simulator_generate_endpoint": "/api/v1/simulator/generate",
    }
