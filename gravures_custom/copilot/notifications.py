"""Kreativ_Notification integration for Sentinel alerts.

Uses the existing Kreativ_Notification app (multi-channel dispatcher + inbound bot)
to deliver Sentinel alerts via WhatsApp, Email, SMS, etc.

This module does NOT send notifications directly - it creates Notification Log
records that the Kreativ_Notification dispatcher picks up and routes.
"""

from __future__ import annotations

import json

import frappe
from frappe.utils import now

from .guard import guarded
from .utils import ok, fail


ALERT_DOCTYPES = {
    "dispatch_anomaly": "Dispatch Anomaly Alert",
    "stage_bottleneck": "Stage Bottleneck Alert",
    "rate_deviation": "Rate Deviation Alert",
}


def _get_recipients(alert_type: str) -> list[str]:
    """Get recipient list from Notification Settings or a dedicated doctype."""
    # Try to find a Copilot Alert Settings single doctype
    if frappe.db.exists("DocType", "Copilot Alert Settings"):
        try:
            settings = frappe.get_single("Copilot Alert Settings")
            recipients = settings.get(alert_type + "_recipients") or ""
            return [r.strip() for r in recipients.split(",") if r.strip()]
        except Exception:  # noqa: BLE001
            pass
    # Fallback: System Managers
    return frappe.get_all(
        "Has Role",
        filters={"role": "System Manager", "parenttype": "User"},
        pluck="parent",
    )


@frappe.whitelist()
@guarded
def create_sentinel_alert(alert_type: str, payload: str | dict, channels: str | list = None) -> dict:
    """Create a notification log for the Kreativ_Notification dispatcher.

    Args:
        alert_type: One of dispatch_anomaly, stage_bottleneck, rate_deviation
        payload: Dict or JSON string with alert details
        channels: List of channels (WhatsApp, Email, SMS) or JSON string

    Returns the Notification Log name.
    """
    if isinstance(payload, str):
        payload = json.loads(payload)

    if isinstance(channels, str):
        channels = json.loads(channels)
    if not channels:
        channels = ["Email", "WhatsApp"]

    recipients = _get_recipients(alert_type)
    if not recipients:
        return fail("No recipients configured for this alert type")

    # Build message
    title = ALERT_DOCTYPES.get(alert_type, "Copilot Alert")
    message = _format_alert(alert_type, payload)

    # Create Notification Log (what Kreativ_Notification watches)
    log = frappe.get_doc({
        "doctype": "Notification Log",
        "subject": title,
        "email_content": message,
        "for_user": ", ".join(recipients),
        "type": "Alert",
        "document_type": "Copilot Sentinel",
        "document_name": f"{alert_type}-{now().replace(' ', '-').replace(':', '-')}",
        "from_user": frappe.session.user,
    })
    log.insert(ignore_permissions=True)

    # Also create a Copilot Alert record for tracking (if doctype exists)
    if frappe.db.exists("DocType", "Copilot Alert"):
        alert_doc = frappe.get_doc({
            "doctype": "Copilot Alert",
            "alert_type": alert_type,
            "payload": json.dumps(payload),
            "channels": ", ".join(channels),
            "recipients": ", ".join(recipients),
            "notification_log": log.name,
            "status": "Queued",
        })
        alert_doc.insert(ignore_permissions=True)

    return ok(name=log.name, recipients=recipients, channels=channels, message=message[:200])


def _format_alert(alert_type: str, payload: dict) -> str:
    """Format alert payload into human-readable message."""
    if alert_type == "dispatch_anomaly":
        last = payload.get("last_day", {})
        avg = payload.get("seven_day_avg", 0)
        return (
            f"🚨 *Dispatch Anomaly Detected*\n\n"
            f"Last day ({last.get('dispatch_date')}): {last.get('cylinders')} cylinders\n"
            f"7-day average: {avg} cylinders\n"
            f"Drop: {round((1 - last.get('cylinders', 0) / max(avg, 1)) * 100, 1)}%\n\n"
            f"Check shop floor for issues."
        )
    elif alert_type == "stage_bottleneck":
        bottleneck = payload.get("bottleneck", {})
        return (
            f"🔴 *Production Bottleneck*\n\n"
            f"Stage: {bottleneck.get('stage')}\n"
            f"Cylinders in progress: {bottleneck.get('wip')}\n\n"
            f"All stages:\n" +
            "\n".join(f"  • {r['stage']}: {r['wip']}" for r in payload.get("all_stages", []))
        )
    elif alert_type == "rate_deviation":
        deviations = payload.get("deviations", [])
        lines = [f"💰 *Rate Deviation Alert* ({len(deviations)} SOs)"]
        for d in deviations[:5]:
            lines.append(
                f"  • {d['so']} ({d['customer']}): SO rate {d['so_rate']} vs "
                f"Card {d['card_column']} {d['card_rate']} ({d['deviation_pct']}%)"
            )
        if len(deviations) > 5:
            lines.append(f"  ... and {len(deviations) - 5} more")
        return "\n".join(lines)
    return json.dumps(payload, indent=2)


@frappe.whitelist()
@guarded
def test_notification(alert_type: str = "dispatch_anomaly") -> dict:
    """Send a test alert to verify the notification pipeline."""
    test_payloads = {
        "dispatch_anomaly": {
            "last_day": {"dispatch_date": "2026-11-28", "cylinders": 12},
            "seven_day_avg": 45.3,
        },
        "stage_bottleneck": {
            "bottleneck": {"stage": "Chrome", "wip": 35},
            "all_stages": [
                {"stage": "Chrome", "wip": 35},
                {"stage": "Engraving", "wip": 12},
                {"stage": "Polishing", "wip": 8},
            ],
        },
        "rate_deviation": {
            "deviations": [
                {"so": "SO-00123", "customer": "ABC Print", "so_rate": 1200, "card_column": "f800", "card_rate": 950, "deviation_pct": 26.3},
            ],
        },
    }
    return create_sentinel_alert(alert_type, test_payloads.get(alert_type, {}), ["Email"])


@frappe.whitelist()
@guarded
def sentinel_scheduled_check() -> dict:
    """Run all Sentinel checks and send alerts if needed.

    This is meant to be called by a Scheduled Job (e.g. every hour).
    """
    from copilot.agents import _get_orchestrator

    orch = _get_orchestrator()
    alerts_sent = []

    for check_type in ("dispatch_anomaly", "stage_bottleneck", "rate_deviation"):
        result = orch.run_sentinel(check_type)
        output = result.output or {}
        alert_msg = output.get("alert")
        if alert_msg:
            sent = create_sentinel_alert(check_type, output)
            alerts_sent.append({"check": check_type, "alert": alert_msg, "sent": sent})

    return ok(checks_run=3, alerts_sent=alerts_sent)


# Register in ToolRegistry
from .agents import ToolRegistry
ToolRegistry.register("create_sentinel_alert", create_sentinel_alert)
ToolRegistry.register("test_notification", test_notification)
ToolRegistry.register("sentinel_scheduled_check", sentinel_scheduled_check)