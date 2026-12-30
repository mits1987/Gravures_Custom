"""Delivery Time Analysis API for Customer Portal."""

import frappe
from frappe import _
from frappe.utils import add_months, getdate


@frappe.whitelist(allow_guest=False)
def get_delivery_time_data(period="6m"):
    """
    Get delivery time analysis data for the logged-in portal user's customer.
    Returns data for chart showing delivery buckets:
    1 day, 2 days, 3 days, 4-5 days, 6-7 days, 7-10 days, > 10 days

    :param period: Time window - "3m" (3 months), "6m" (6 months), "12m" (12 months)
    """
    # Get the customer linked to the current portal user
    customer = get_portal_customer()
    if not customer:
        return {"error": _("No customer linked to this user")}

    # Determine date filter based on period
    today = getdate()
    period_map = {
        "3m": add_months(today, -3),
        "6m": add_months(today, -6),
        "12m": add_months(today, -12),
    }
    start_date = period_map.get(period, add_months(today, -6))

    # Build filters with date window
    filters = {"customer": customer, "posting_date": [">=", start_date]}

    # Get all delivery notes for this customer within the period
    delivery_notes = frappe.get_all(
        "Delivery Note",
        filters=filters,
        fields=["name", "posting_date"],
        order_by="posting_date desc",
    )

    # Define buckets
    buckets = [
        {"label": "1 Day", "min_days": 0, "max_days": 1, "color": "#28a745"},
        {"label": "2 Days", "min_days": 2, "max_days": 2, "color": "#20c997"},
        {"label": "3 Days", "min_days": 3, "max_days": 3, "color": "#17a2b8"},
        {"label": "4-5 Days", "min_days": 4, "max_days": 5, "color": "#ffc107"},
        {"label": "6-7 Days", "min_days": 6, "max_days": 7, "color": "#fd7e14"},
        {"label": "7-10 Days", "min_days": 8, "max_days": 10, "color": "#dc3545"},
        {"label": "> 10 Days", "min_days": 11, "max_days": 999, "color": "#6f42c1"},
    ]

    # Initialize bucket counts
    bucket_data = {b["label"]: 0 for b in buckets}
    total_orders = 0

    # Process each delivery note
    for dn in delivery_notes:
        # Get items linked to sales orders
        items = frappe.get_all(
            "Delivery Note Item",
            filters={"parent": dn.name},
            fields=["against_sales_order"],
        )

        for item in items:
            if item.against_sales_order:
                so = frappe.get_doc("Sales Order", item.against_sales_order)
                order_date = so.transaction_date
                delivery_date = dn.posting_date

                if order_date and delivery_date:
                    diff = (delivery_date - order_date).days
                    # Find matching bucket
                    for bucket in buckets:
                        if bucket["min_days"] <= diff <= bucket["max_days"]:
                            bucket_data[bucket["label"]] += 1
                            total_orders += 1
                            break

    # Prepare chart data
    labels = [b["label"] for b in buckets]
    values = [bucket_data[b["label"]] for b in buckets]
    colors = [b["color"] for b in buckets]

    # Calculate average delivery time
    avg_days = 0
    if total_orders > 0:
        all_diffs = []
        for dn in delivery_notes:
            items = frappe.get_all(
                "Delivery Note Item",
                filters={"parent": dn.name},
                fields=["against_sales_order"],
            )
            for item in items:
                if item.against_sales_order:
                    so = frappe.get_doc("Sales Order", item.against_sales_order)
                    order_date = so.transaction_date
                    delivery_date = dn.posting_date
                    if order_date and delivery_date:
                        all_diffs.append((delivery_date - order_date).days)
        if all_diffs:
            avg_days = sum(all_diffs) / len(all_diffs)

    # Period label for display
    period_labels = {
        "3m": _("Last 3 Months"),
        "6m": _("Last 6 Months"),
        "12m": _("Last 12 Months"),
    }

    return {
        "chart": {
            "labels": labels,
            "datasets": [{
                "name": _("Orders Delivered"),
                "values": values,
                "backgroundColor": colors
            }]
        },
        "summary": {
            "total_orders": total_orders,
            "avg_delivery_days": round(avg_days, 1),
            "period": period_labels.get(period, period_labels["6m"]),
            "buckets": [
                {"label": b["label"], "count": bucket_data[b["label"]], "color": b["color"]}
                for b in buckets
            ]
        }
    }


def get_portal_customer():
    """Get the customer linked to the current portal user."""
    user = frappe.session.user
    if user == "Guest":
        return None

    # Get customer from Portal User child table in Customer
    customer = frappe.db.sql("""
        SELECT parent FROM `tabPortal User`
        WHERE user = %s AND parenttype = 'Customer'
        LIMIT 1
    """, (user,), as_dict=True)

    if customer:
        return customer[0].parent

    # Fallback: try customer with matching email
    customer = frappe.db.get_value("Customer", {"email_id": user}, "name")
    if customer:
        return customer

    return None


@frappe.whitelist(allow_guest=False)
def get_delivery_time_summary():
    """Get a quick summary for dashboard cards."""
    data = get_delivery_time_data()
    if "error" in data:
        return data

    return {
        "total_delivered": data["summary"]["total_orders"],
        "avg_days": data["summary"]["avg_delivery_days"],
        "on_time_pct": calculate_on_time_percentage(data)
    }


def calculate_on_time_percentage(data):
    """Calculate percentage of orders delivered within 7 days."""
    total = data["summary"]["total_orders"]
    if total == 0:
        return 0
    on_time = sum(
        b["count"] for b in data["summary"]["buckets"]
        if b["label"] in ["1 Day", "2 Days", "3 Days", "4-5 Days", "6-7 Days"]
    )
    return round((on_time / total) * 100, 1)
