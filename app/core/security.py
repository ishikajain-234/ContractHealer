import hashlib
import hmac
from typing import Optional


def generate_hmac_signature(payload_bytes: bytes, secret: str) -> str:
    """Generate SHA256 HMAC signature prefixed with 'sha256='.

    Args:
        payload_bytes: Raw request body as bytes.
        secret: Secret key for HMAC.

    Returns:
        String signature in the format 'sha256=<hex_digest>'.
    """
    digest = hmac.new(
        key=secret.encode("utf-8"),
        msg=payload_bytes,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_hmac_signature(
    payload_bytes: bytes,
    signature_header: Optional[str],
    secret: str,
) -> bool:
    """Verify HMAC signature in constant time against raw request body.

    Supports both 'sha256=<hash>' and raw hex strings.

    Args:
        payload_bytes: Raw bytes received in request body.
        signature_header: The signature header string (e.g. from X-Signature-256).
        secret: HMAC secret key.

    Returns:
        True if signature is valid, False otherwise.
    """
    if not signature_header:
        return False

    # Extract hex digest if prefixed with 'sha256='
    expected_prefix = "sha256="
    if signature_header.startswith(expected_prefix):
        provided_digest = signature_header[len(expected_prefix) :]
    else:
        provided_digest = signature_header

    calculated_digest = hmac.new(
        key=secret.encode("utf-8"),
        msg=payload_bytes,
        digestmod=hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(provided_digest.strip(), calculated_digest)
