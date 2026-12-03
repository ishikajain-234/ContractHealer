from typing import Any
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.simulator.drift_simulator import (
    DriftType,
    generate_all_drift_examples,
    generate_drifted_payload,
)

router = APIRouter(prefix="/api/v1/simulator", tags=["simulator"])


class GenerateDriftRequest(BaseModel):
    source_name: str = Field(..., description="Webhook source name, e.g. 'shopify' or 'stripe'")
    drift_type: str = Field(..., description="Schema drift mutation type")


class GenerateDriftResponse(BaseModel):
    source_name: str
    drift_type: str
    description: str
    base_valid_payload: dict[str, Any]
    drifted_payload: dict[str, Any]


@router.post("/generate", response_model=GenerateDriftResponse, status_code=status.HTTP_200_OK)
def api_generate_drift(req: GenerateDriftRequest) -> GenerateDriftResponse:
    """Generate an intentional schema drift mutation for a webhook payload."""
    try:
        result = generate_drifted_payload(req.source_name, req.drift_type)
        return GenerateDriftResponse(**result)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )


@router.get("/types", status_code=status.HTTP_200_OK)
def api_list_drift_types() -> dict[str, Any]:
    """List all supported drift mutation types."""
    return {
        "supported_types": [d.value for d in DriftType],
        "supported_sources": ["shopify", "stripe"],
    }


@router.get("/examples/{source_name}", status_code=status.HTTP_200_OK)
def api_get_drift_examples(source_name: str) -> dict[str, Any]:
    """Generate all drift variations for a given source."""
    try:
        return generate_all_drift_examples(source_name)
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
