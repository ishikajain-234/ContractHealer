from pydantic import BaseModel, Field


class ShopifyCustomerPayload(BaseModel):
    """Simple schema representing an incoming Shopify customer webhook payload."""

    customer_id: str = Field(..., description="Unique customer identifier")
    email: str = Field(..., description="Customer email address")
    first_name: str = Field(..., description="Customer first name")
    last_name: str = Field(..., description="Customer last name")
    total_orders: int = Field(ge=0, default=0, description="Total completed orders")
    is_verified: bool = Field(default=False, description="Verification status")
