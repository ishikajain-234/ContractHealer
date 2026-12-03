"""Alerting & Incident Dispatcher for ContractHealer.

Handles automated notification dispatching when an unrecoverable schema drift occurs
(needs_human_review) or when an adapter trips the circuit breaker into degraded mode.
Supports Slack/Webhook HTTP dispatch, logging, and in-memory audit log retention.
"""

from datetime import datetime, timezone
from enum import Enum
import logging
from typing import Any, Optional
import uuid

import httpx

from app.config import ALERT_CHANNEL, ALERT_WEBHOOK_URL, SLACK_WEBHOOK_URL

logger = logging.getLogger("contract_healer.alerting")


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertType(str, Enum):
    NEEDS_HUMAN_REVIEW = "needs_human_review"
    CIRCUIT_BREAKER_TRIPPED = "circuit_breaker_tripped"
    ADAPTER_PROMOTED = "adapter_promoted"
    ANOMALOUS_PAYLOAD = "anomalous_payload"


# In-memory audit log of dispatched alerts
_ALERT_AUDIT_LOG: list[dict[str, Any]] = []


def _get_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_slack_message(
    event_type: str,
    source: str,
    message: str,
    severity: str,
    item_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Format rich Slack Block Kit notification payload."""
    severity_emoji = {
        "INFO": "ℹ️",
        "WARNING": "⚠️",
        "CRITICAL": "🚨",
    }.get(severity.upper(), "📢")

    title = f"{severity_emoji} *ContractHealer Incident Alert: {event_type.upper()}*"
    fields = [
        {"type": "mrkdwn", "text": f"*Source:*\n`{source}`"},
        {"type": "mrkdwn", "text": f"*Severity:*\n`{severity}`"},
    ]
    if item_id:
        fields.append({"type": "mrkdwn", "text": f"*DLQ Item ID:*\n`{item_id}`"})
    fields.append({"type": "mrkdwn", "text": f"*Timestamp:*\n`{_get_utc_now()}`"})

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"ContractHealer: {event_type.replace('_', ' ').title()}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": title}},
        {"type": "section", "fields": fields},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Details:*\n>{message}"}},
    ]

    if metadata:
        meta_str = " | ".join(f"{k}: `{v}`" for k, v in metadata.items() if v is not None)
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": meta_str}]})

    return {
        "channel": ALERT_CHANNEL,
        "text": f"[{severity}] ContractHealer Alert: {message}",
        "blocks": blocks,
    }


def dispatch_alert(
    event_type: str,
    source: str,
    message: str,
    severity: str = "WARNING",
    item_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    webhook_url: Optional[str] = None,
) -> dict[str, Any]:
    """Dispatch an incident alert to configured notification channels and audit log.

    Args:
        event_type: Category of event (e.g. 'needs_human_review', 'circuit_breaker_tripped')
        source: Webhook vendor or integration name (e.g. 'shopify', 'stripe')
        message: Diagnostic message or failure rationale
        severity: Alert severity ('INFO', 'WARNING', 'CRITICAL')
        item_id: Optional DLQ record identifier
        metadata: Optional dictionary with additional telemetry
        webhook_url: Optional webhook URL override

    Returns:
        The registered alert record dictionary.
    """
    alert_id = f"alt_{uuid.uuid4().hex[:12]}"
    record = {
        "alert_id": alert_id,
        "event_type": event_type,
        "source": source,
        "message": message,
        "severity": severity,
        "item_id": item_id,
        "metadata": metadata or {},
        "timestamp": _get_utc_now(),
        "dispatched_webhook": False,
    }

    # 1. Log alert locally with corresponding severity
    log_msg = f"[ALERT - {severity}] [{event_type}] source={source} item={item_id}: {message}"
    if severity == "CRITICAL":
        logger.critical(log_msg)
    elif severity == "WARNING":
        logger.warning(log_msg)
    else:
        logger.info(log_msg)

    # 2. Append to in-memory audit log (capped at 500 records)
    _ALERT_AUDIT_LOG.append(record)
    if len(_ALERT_AUDIT_LOG) > 500:
        _ALERT_AUDIT_LOG.pop(0)

    # 3. HTTP dispatch if webhook is configured
    target_url = webhook_url or ALERT_WEBHOOK_URL or SLACK_WEBHOOK_URL
    if target_url:
        try:
            slack_payload = build_slack_message(
                event_type=event_type,
                source=source,
                message=message,
                severity=severity,
                item_id=item_id,
                metadata=metadata,
            )
            with httpx.Client(timeout=2.0) as client:
                res = client.post(target_url, json=slack_payload)
                if res.status_code in (200, 204):
                    record["dispatched_webhook"] = True
                    logger.info("Successfully dispatched incident alert to webhook (%s)", target_url)
                else:
                    logger.warning("Webhook returned status %d for incident alert", res.status_code)
        except Exception as exc:
            logger.warning("Failed to dispatch alert webhook to %s: %s", target_url, exc)

    return record


def list_alerts(limit: int = 50, source_filter: Optional[str] = None) -> list[dict[str, Any]]:
    """Return recent incident alerts in reverse chronological order."""
    records = list(reversed(_ALERT_AUDIT_LOG))
    if source_filter:
        s_norm = source_filter.lower().strip()
        records = [r for r in records if r["source"].lower() == s_norm]
    return records[:limit]


def clear_alerts() -> None:
    """Clear in-memory alert audit log (used for testing)."""
    _ALERT_AUDIT_LOG.clear()
    logger.info("Cleared alert audit log")
