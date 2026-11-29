"""Access rules for the Gravures app entry points.

The apps screen shows a tile per app, and a tile that leads nowhere is worse
than no tile at all: it offers a user an app they cannot use. The check below
answers the only question that matters -- does this user have anything in this
app to open -- by asking whether they can read one of the entries the app
lands on.
"""

import frappe
from frappe.utils.user import is_website_user

# The doctypes the Gravures app opens on: the production doctype and the
# bridge administration doctypes.
APP_DOCTYPES = (
	"Graphics Work",
	"KG Bridge Settings",
	"KG Bridge Sync Log",
)

# The dispatch reports, which live in the same module. A report is not a
# doctype, so it is gated by the roles on its `Has Role` rows rather than by
# a doctype permission -- the same rule the desk's own sidebar uses.
APP_REPORTS = (
	"Dispatch By Jobtype",
	"Dispatch with Details",
	"Dispatch Monthly Jobtype",
	"Dispatch Monthly Customer",
	"Dispatch By Custom_Closed",
)


def check_app_permission() -> bool:
	"""Whether this user may open the Gravures app from the apps screen."""
	if frappe.session.user == "Administrator":
		return True

	if is_website_user():
		return False

	if any(frappe.has_permission(doctype, "read", throw=False) for doctype in APP_DOCTYPES):
		return True

	allowed_roles = frappe.get_all(
		"Has Role",
		filters={"parent": ("in", APP_REPORTS), "parenttype": "Report"},
		pluck="role",
	)

	return bool(set(frappe.get_roles()).intersection(allowed_roles))
