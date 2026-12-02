import frappe
from frappe.database.schema import add_column

# "Workflow Date Field Item" is the child table of "Workflow Date Field Mapping".
# The DocType definition was missing "istable": 1, so every site that synced it
# from the app got a plain table instead of a child table - no parent,
# parenttype or parentfield columns.  The rows then land in the table without
# a link to their parent and every lookup that filters by parent fails with
# "Unknown column 'parent'".
#
# Frappe only creates those columns while it creates the table, and it skips
# its own add_child_table_fields() for a freshly imported DocType, so a site
# that already has the table has to get the columns added explicitly.

CHILD_DOCTYPE = "Workflow Date Field Item"
CHILD_COLUMNS = ("parent", "parenttype", "parentfield")


def execute():
	"""Add the child table columns to Workflow Date Field Item if they are missing."""
	if not frappe.db.exists("DocType", CHILD_DOCTYPE):
		return

	if not frappe.db.get_value("DocType", CHILD_DOCTYPE, "istable"):
		return

	existing = frappe.db.get_table_columns(CHILD_DOCTYPE)
	added = [column for column in CHILD_COLUMNS if column not in existing]

	for column in added:
		add_column(CHILD_DOCTYPE, column, "Data")

	if added:
		frappe.clear_cache(doctype=CHILD_DOCTYPE)
		frappe.logger().info(
			f"ensure_workflow_date_field_item_child_table: added {', '.join(added)} "
			f"to {CHILD_DOCTYPE}"
		)
