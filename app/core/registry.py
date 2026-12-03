from typing import Optional, Type
from pydantic import BaseModel

from app.config import DEFAULT_HMAC_SECRET, SOURCE_SECRETS
from app.models.shopify import ShopifyCustomerPayload
from app.models.stripe import StripePaymentEvent

# Registry mapping source name -> Pydantic Model
_REGISTRY: dict[str, Type[BaseModel]] = {
    "shopify": ShopifyCustomerPayload,
    "stripe": StripePaymentEvent,
}


def get_model_for_source(source_name: str) -> Optional[Type[BaseModel]]:
    """Retrieve the expected Pydantic model for a given source name."""
    return _REGISTRY.get(source_name.lower())


def get_secret_for_source(source_name: str) -> str:
    """Retrieve the configured HMAC secret for a source."""
    return SOURCE_SECRETS.get(source_name.lower(), DEFAULT_HMAC_SECRET)


def list_registered_sources() -> list[str]:
    """List all registered webhook sources."""
    return list(_REGISTRY.keys())
