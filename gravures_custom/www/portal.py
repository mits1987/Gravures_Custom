"""The customer portal home page with delivery time analysis."""

import frappe
from frappe import _
from frappe.utils import add_months, format_date, getdate
from frappe.www import portal as core_portal

no_cache = 1

# The Insights chart the dashboard reads.
CHART_NAME = "portal-order-status-6m-chart"

# The window the dashboard shows. The chart's own query carries the same
# window; this only labels it.
WINDOW_MONTHS = 6

# How each measure of the chart is presented. The key is the chart's own id
# for the measure, so renaming a measure in Insights keeps the card working.
CARDS = {
	"orders": {"label": _("Orders"), "hint": _("Sales orders raised")},
	"closed": {"label": _("Closed Orders"), "hint": _("Completed or closed")},
	"open": {"label": _("Open / Not Billed"), "hint": _("Still in progress")},
	"ontime": {
		"label": _("On-time Delivery"),
	},
}


def get_context(context, **dict_params):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/portal"
		raise frappe.Redirect

	# Get core portal context (sets up sidebar, etc.)
	core_portal.get_context(context, **dict_params)

	if frappe.local.form_dict.doctype:
		return context

	# Add sidebar title
	context.sidebar_title = "Navigation"

	# Add delivery time analysis dashboard (template references context.dashboard)
	context.dashboard = get_dashboard()

	return context


def get_dashboard():
	"""The dashboard's numbers, as the signed-in customer may read them."""
	dashboard = {"cards": [], "period": period_label(), "available": False}

	try:
		from insights.api.view import get_chart_data

		data = get_chart_data(chart=CHART_NAME)
	except (ImportError, frappe.DoesNotExistError):
		# Insights is not installed here, or the chart was never created.
		return dashboard
	except frappe.PermissionError:
		# The reader may not read the chart. There is nothing to show them.
		return dashboard
	except Exception:
		frappe.log_error(title="Portal dashboard")
		return dashboard

	if data.get("not_permitted"):
		# The reader may open the chart but not read the rows behind it.
		return dashboard

	dashboard["available"] = True
	dashboard["cards"] = build_cards(data)

	return dashboard


def build_cards(data):
	"""The cards, in the order the chart lists its measures."""
	chart = data.get("chart") or {}
	columns = (chart.get("config") or {}).get("number_columns") or []
	rows = data.get("rows") or []
	row = rows[0] if rows else {}

	cards = []
	for column in columns:
		name = column.get("measure_name") or column.get("id")
		meta = CARDS.get(column.get("id")) or {}
		cards.append(
			{
				"id": column.get("id"),
				"label": meta.get("label") or name,
				"hint": meta.get("hint"),
				"value": format_value(row.get(name), column.get("format")),
			}
		)

	return cards


def format_value(value, number_format):
	"""The value of a card, as the customer reads it."""
	if value is None:
		# A ratio with nothing behind it has no value to show.
		return "—"

	if number_format == "percent":
		return "{0:.1f}%".format(float(value) * 100)

	try:
		return "{0:,}".format(int(value))
	except (TypeError, ValueError):
		return str(value)


def period_label():
	"""The dates the dashboard covers."""
	today = getdate()
	start = add_months(today, -WINDOW_MONTHS)

	return "{0} - {1}".format(
		format_date(start, "d MMM YYYY"), format_date(today, "d MMM YYYY")
	)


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
