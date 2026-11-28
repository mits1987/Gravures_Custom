"""Audit trail for the KG bridge.

Both the source and the target write rows into ``KG Bridge Sync Log``.  On the
source the row records a push attempt, on the target it records what was
actually created/updated.  The target side is what allows an Address to be
linked to a Customer that was renamed during the sync.
"""

import json

import frappe

ENTITIES = (
	"Customer",
	"Address",
	"Item",
	"Drawing Details",
	"Sales Order",
	"Sales Invoice",
)

STATUSES = ("Success", "Skipped", "Failed", "Mismatch", "Pending")


def log_sync(
	entity,
	source_doctype,
	source_docname,
	target_doctype=None,
	target_docname=None,
	status="Success",
	error=None,
	details=None,
	source_site=None,
):
	"""Write one audit row.  Never raises - logging must not break a sync."""
	try:
		if isinstance(details, (dict, list)):
			details = json.dumps(details, default=str)
		doc = frappe.get_doc(
			{
				"doctype": "KG Bridge Sync Log",
				"source_site": source_site or frappe.local.site,
				"entity": entity,
				"source_doctype": source_doctype,
				"source_docname": source_docname or "",
				"target_doctype": target_doctype or source_doctype,
				"target_docname": target_docname or "",
				"status": status,
				"error": (error or "")[:2000] or None,
				"details": details,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name
	except Exception:
		frappe.log_error(title="KG Bridge Log Failure", message=frappe.get_traceback())
		return None


def find_mapping(source_doctype, source_docname):
	"""Return the target name a source document was mapped to (if any)."""
	if not frappe.db.table_exists("KG Bridge Sync Log"):
		return None
	return frappe.db.get_value(
		"KG Bridge Sync Log",
		{
			"source_doctype": source_doctype,
			"source_docname": source_docname,
			"status": "Success",
		},
		"target_docname",
	)


def has_success(entity, source_docname):
	"""True when the entity was already synced successfully."""
	if not frappe.db.table_exists("KG Bridge Sync Log"):
		return False
	return bool(
		frappe.db.exists(
			"KG Bridge Sync Log",
			{
				"entity": entity,
				"source_docname": source_docname,
				"status": "Success",
			},
		)
	)
