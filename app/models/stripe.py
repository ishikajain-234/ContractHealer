from pydantic import BaseModel, Field


class CustomerDetails(BaseModel):
    """Customer information inside Stripe webhook."""

    id: str = Field(..., description="Stripe customer ID, e.g. cus_123")
    email: str = Field(..., description="Customer billing email")
    country: str = Field(..., description="Country code (ISO 3166-1 alpha-2)")


class PaymentMethod(BaseModel):
    """Payment method details."""

    type: str = Field(..., description="Payment method category (card, bank, etc.)")
    card_brand: str = Field(..., description="Card issuer brand (visa, mastercard)")
    last4: str = Field(..., description="Last 4 digits of payment card")


class PaymentData(BaseModel):
    """Nested payload data containing transaction specifics."""

    amount: int = Field(gt=0, description="Transaction amount in minor units (cents)")
    currency: str = Field(..., description="Three-letter currency code (usd, eur, gbp)")
    customer: CustomerDetails = Field(..., description="Customer information")
    payment_method: PaymentMethod = Field(..., description="Payment method data")
    status: str = Field(..., description="Payment status (succeeded, pending, failed)")


class StripePaymentEvent(BaseModel):
    """Nested schema representing a Stripe payment intent webhook event."""

    event_id: str = Field(..., description="Unique event identifier")
    event_type: str = Field(..., description="Webhook event type, e.g. payment_intent.succeeded")
    created_at: int = Field(..., description="Unix timestamp of event generation")
    data: PaymentData = Field(..., description="Nested data object")
