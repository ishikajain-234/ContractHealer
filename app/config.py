import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Base paths
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = os.getenv("CONTRACT_HEALER_DB", str(BASE_DIR / "contract_healer.db"))

# Security / HMAC secrets (per source)
# Default fallback secret is used for local development and testing
DEFAULT_HMAC_SECRET = os.getenv("DEFAULT_HMAC_SECRET", "super-secret-contract-healer-key")

SOURCE_SECRETS: dict[str, str] = {
    "shopify": os.getenv("SHOPIFY_WEBHOOK_SECRET", DEFAULT_HMAC_SECRET),
    "stripe": os.getenv("STRIPE_WEBHOOK_SECRET", DEFAULT_HMAC_SECRET),
}

# Notification & Alerting Configuration
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "")
ALERT_CHANNEL = os.getenv("ALERT_CHANNEL", "#eng-webhook-alerts")
MAX_AGENT_RETRIES = int(os.getenv("MAX_AGENT_RETRIES", "3"))
CANARY_TARGET_SUCCESSES = int(os.getenv("CANARY_TARGET", "3"))

