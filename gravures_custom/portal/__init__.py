"""Portal module for gravures_custom."""
import frappe


def boot_session(bootinfo):
    """Add delivery time analysis to boot info for portal."""
    if frappe.session.user != "Guest":
        customer = frappe.db.get_value("Customer", {"user_id": frappe.session.user}, "name")
        if customer:
            bootinfo.delivery_time_analysis_enabled = True


def get_context(context):
    """Add delivery time analysis to portal context."""
    context.delivery_time_analysis_enabled = True
    return context
