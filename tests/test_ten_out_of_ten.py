import pytest
from pydantic import BaseModel, Field

from app.agent.schema_analyzer import analyze_schema_drift, dereference_schema
from app.core.adapter_registry import (
    clear_adapters,
    get_adapter,
    record_adapter_outcome,
    register_adapter,
)
from app.core.security import generate_hmac_signature
from app.db.dlq import clear_dlq, get_dlq_item, init_db
from app.main import app
from app.sandbox.executor import (
    execute_adapter_in_sandbox,
    validate_code_security,
)
from fastapi.testclient import TestClient

client = TestClient(app)
TEST_SECRET = "test_secret_key"


@pytest.fixture(autouse=True)
def setup_teardown():
    init_db()
    clear_dlq()
    clear_adapters()
    yield
    clear_dlq()
    clear_adapters()


def send_signed(source: str, payload: dict) -> any:
    import json
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = generate_hmac_signature(body_bytes, TEST_SECRET)
    return client.post(
        f"/api/v1/webhooks/{source}",
        content=body_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )


# -----------------------------------------------------------------------------
# 1. Recursive Schema Dereferencer Verification
# -----------------------------------------------------------------------------
class NestedAddress(BaseModel):
    city: str
    zipcode: str


class NestedProfile(BaseModel):
    username: str
    address: NestedAddress


class DeepModel(BaseModel):
    id: str
    profile: NestedProfile


def test_recursive_dereference_schema():
    """Verify that $defs and $ref are completely inlined into a self-contained schema tree."""
    schema = DeepModel.model_json_schema()
    assert "$defs" in schema
    assert "$ref" in str(schema["properties"]["profile"])

    dereferenced = dereference_schema(schema)
    profile_prop = dereferenced["properties"]["profile"]
    assert "properties" in profile_prop
    assert "address" in profile_prop["properties"]
    assert "city" in profile_prop["properties"]["address"]["properties"]


# -----------------------------------------------------------------------------
# 2. AST Security Scanner Exploitation Testing
# -----------------------------------------------------------------------------
def test_ast_security_scanner_blocks_dangerous_calls():
    """Verify that AST scanner blocks forbidden calls before execution."""
    dangerous_code = "def adapt_payload(data):\n    eval('1 + 1')\n    return data"
    is_safe, error = validate_code_security(dangerous_code)
    assert is_safe is False
    assert "Forbidden call to 'eval()'" in error

    open_code = "def adapt_payload(data):\n    open('/etc/passwd')\n    return data"
    is_safe, error = validate_code_security(open_code)
    assert is_safe is False
    assert "Forbidden call to 'open()'" in error


def test_ast_security_scanner_blocks_dunder_escapes():
    """Verify that AST scanner blocks sandbox escape dunders like __subclasses__."""
    exploit_code = """
def adapt_payload(data):
    classes = ().__class__.__bases__[0].__subclasses__()
    return data
"""
    is_safe, error = validate_code_security(exploit_code)
    assert is_safe is False
    assert "Forbidden dunder attribute access" in error


def test_ast_security_scanner_blocks_unauthorized_imports():
    """Verify that imports outside the whitelist are immediately rejected."""
    bad_import = "import os\ndef adapt_payload(data): return data"
    is_safe, error = validate_code_security(bad_import)
    assert is_safe is False
    assert "Unauthorized import module 'os'" in error


# -----------------------------------------------------------------------------
# 3. Adapter Canary Lifecycle & Automatic Promotion
# -----------------------------------------------------------------------------
def test_adapter_canary_auto_promotion_lifecycle():
    """Verify adapter starts in canary and automatically promotes to active after target successes."""
    source = "shopify"
    adapter_code = """
def adapt_payload(data: dict) -> dict:
    import copy
    adapted = copy.deepcopy(data)
    if "user_identifier" in adapted:
        adapted["customer_id"] = adapted.pop("user_identifier")
    return adapted
"""
    # 1. Register with canary_target=3
    record = register_adapter(source, adapter_code, confidence_score=0.98, canary_target=3)
    assert record["status"] == "canary"

    # 2. Simulate 2 live webhook hits -> still in canary
    record_adapter_outcome(source, success=True)
    record_adapter_outcome(source, success=True)
    cached = get_adapter(source)
    assert cached["status"] == "canary"
    assert cached["success_count"] == 2

    # 3. 3rd live hit -> promotes to active!
    record_adapter_outcome(source, success=True)
    cached_active = get_adapter(source)
    assert cached_active["status"] == "active"
    assert cached_active["success_count"] == 3


# -----------------------------------------------------------------------------
# 4. Circuit Breaker Tripping on Live Traffic Failure
# -----------------------------------------------------------------------------
def test_circuit_breaker_tripping_on_live_failure():
    """Verify that if an adapter fails validation on a live incoming webhook, circuit breaker trips to degraded."""
    source = "shopify"
    # Adapter that intentionally emits missing required fields
    broken_adapter_code = """
def adapt_payload(data: dict) -> dict:
    return {"broken": True}
"""
    register_adapter(source, broken_adapter_code, confidence_score=0.90)

    # Simulate live failure
    updated = record_adapter_outcome(source, success=False)
    assert updated["status"] == "degraded"
    assert updated["failure_count"] == 1

    # get_adapter must now return None to prevent using degraded adapter
    assert get_adapter(source) is None
