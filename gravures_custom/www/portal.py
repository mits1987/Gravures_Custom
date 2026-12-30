"""The customer portal home page with delivery time analysis."""

import frappe
from frappe import _
from frappe.www import portal as core_portal

no_cache = 1


def get_context(context, **dict_params):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/portal"
		raise frappe.Redirect

	# Get core portal context (sets up sidebar, etc.)
	core_portal.get_context(context, **dict_params)

	if frappe.local.form_dict.doctype:
		return context

	# Add sidebar title from Portal Settings
	portal_settings = frappe.get_doc("Portal Settings")
	if portal_settings.sidebar_title:
		context.sidebar_title = portal_settings.sidebar_title

	# Add delivery time analysis dashboard
	context.delivery_dashboard = get_delivery_dashboard()

	return context


def get_delivery_dashboard():
	"""Get delivery time analysis data for the current portal user's customer."""
	customer = get_portal_customer()
	if not customer:
		return {"available": False}

	# Get all delivery notes for this customer
	delivery_notes = frappe.get_all(
		"Delivery Note",
		filters={"customer": customer, "docstatus": 1},
		fields=["name", "posting_date"]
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
			fields=["against_sales_order"]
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

	# Calculate average delivery time
	avg_days = 0
	if total_orders > 0:
		all_diffs = []
		for dn in delivery_notes:
			items = frappe.get_all(
				"Delivery Note Item",
				filters={"parent": dn.name},
				fields=["against_sales_order"]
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

	return {
		"available": True,
		"total_orders": total_orders,
		"avg_delivery_days": round(avg_days, 1),
		"buckets": [
			{"label": b["label"], "count": bucket_data[b["label"]], "color": b["color"]}
			for b in buckets
		]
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
	""", (frappe.session.user,), as_dict=True)

	if customer:
		return customer[0].parent

	# Fallback: try customer with matching email
	customer = frappe.db.get_value("Customer", {"email_id": user}, "name")
	if customer:
		return customer

	return None
