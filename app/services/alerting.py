"""Re-export alerting module from app.core.alerting for backward compatibility."""

from app.core.alerting import (
    AlertSeverity,
    AlertType,
    build_slack_message,
    clear_alerts,
    dispatch_alert,
    list_alerts,
)

__all__ = [
    "AlertSeverity",
    "AlertType",
    "build_slack_message",
    "clear_alerts",
    "dispatch_alert",
    "list_alerts",
]
