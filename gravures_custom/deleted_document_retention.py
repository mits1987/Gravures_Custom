"""Retention for the "Deleted Document" archive.

`frappe.model.delete_doc.delete_doc()` writes two things when a document is
deleted:

1. a full JSON snapshot of the document into `tabDeleted Document`
   (`add_to_deleted_document`), so the Desk can restore it, and
2. a `comment_type='Deleted'` row into `tabComment` with the doctype, the
   name, the time and the user who deleted it (`insert_feed`).

Neither is a log table, and Frappe ships no job that prunes either.  On
kreativ316 the archive had grown to 49,766 rows / 106 MB (24% of the
database) and `tabComment` to 49,454 rows / 28.5 MB.

What this job does
------------------

It prunes the `tabDeleted Document` archive with a **per-doctype window**:

* system / regenerable artefacts (scheduled job types, attendance rows,
  property setters, log tables, report and workspace definitions, ...) are
  removed after `MACHINE_RETENTION_DAYS`.  Every one of those documents is
  recreated by the next migrate, the next attendance rebuild or the next
  sync - the snapshot is worthless and was the bulk of the space.
* everything else - the business documents (Sales Order, Job Card,
  Payment Entry, Customer, ...) - is kept for `BUSINESS_RETENTION_DAYS`
  (5 years), because that snapshot is the only surviving copy of a
  document that was deleted outright.
* a doctype that is in neither list is treated as business and kept for
  5 years.  A new doctype must never start losing its history by
  accident.

The split is deliberately biased towards keeping: a doctype only gets the
short window when it is EXPLICITLY listed as machine state, so a new
business doctype can never start losing its history by accident.

What this job never touches
---------------------------

**`tabVersion`** - the what/who/when-changed history of every document.
Frappe's `delete_dynamic_links()` removes the Version rows of a document
when it is deleted, so for a deleted document the `tabDeleted Document`
snapshot is the last copy of its contents; for a document that still
exists, `tabVersion` is the change history and nothing in Frappe ever
prunes it.  This job must not delete a single Version row.

**`tabComment`** - including the `comment_type='Deleted'` rows, which are
the only record of *who* deleted a document and *when* (a hard delete
writes no `tabDeleted Document` row either).  They are a few hundred bytes
each and they are the forensic trail.

The windows can be overridden per site in `site_config.json`:

    "deleted_document_machine_retention_days": 30,
    "deleted_document_business_retention_days": 1825
"""

from datetime import timedelta

import frappe

# System artefacts: regenerable, never worth keeping for years.
MACHINE_RETENTION_DAYS = 30

# Business documents: the audit trail the business wants to keep.
BUSINESS_RETENTION_DAYS = 1825  # 5 years

# Doctypes whose Deleted Document snapshot is regenerable system state.
# Everything NOT in this list is kept for BUSINESS_RETENTION_DAYS.
MACHINE_DOCTYPES = frozenset(
	{
		# scheduler / job plumbing
		"Scheduled Job Type",
		"Scheduled Job Log",
		"Patch Log",
		"Access Log",
		"Activity Log",
		# attendance rebuild artefacts
		"KG Employee Attendance Shift",
		"Employee Shift",
		"Employee Checkin",
		"KG Monthly Attendance Summary",
		"Shift Assignment",
		# customisation / configuration
		"Property Setter",
		"Custom Field",
		"Custom DocPerm",
		"DocType",
		"Module Def",
		"Module Onboarding",
		"Client Script",
		"Server Script",
		"Report",
		"Auto Email Report",
		"Print Format",
		"Dashboard Chart",
		"Dashboard Chart Source",
		"Number Card",
		"Workspace",
		"Workspace Sidebar",
		"Sidebar",
		"Sidebar Item",
		"Desktop Icon",
		"Desktop Layout",
		"Page",
		"Web Form",
		"Web Template",
		"Role",
		"Role Profile",
		"User Permission",
		"User Type Module",
		"Has Role",
		"Workflow",
		"Workflow Action",
		"Workflow State",
		"Workflow Action Master",
		"Document Naming Rule",
		"Notification",
		"Notification Settings",
		# log-ish / transient
		"Error Log",
		"Email Queue",
		"WhatsApp Send Log",
		"Data Import Log",
		"Data Import",
		"File",
		"DocShare",
		"Comment",
		"View Log",
		"Stock Reconciliation",
		"Task",
		"ToDo",
		"Custom HTML Block",
		# settings singles that the app recreates
		"HR Settings",
		"Payroll Settings",
		"Leave Control Panel",
		"Employee Attendance Tool",
		"Employee Self Service Settings",
		"ESS Notification Settings",
		"KG Attendance Settings",
		"WhatsApp Settings",
		"Company Policy",
		"GST Settings",
		"GST Invoice Management System",
		"GSTR-1",
		"Paytm Settings",
		"PayPal Settings",
		"Razorpay Settings",
		"Webshop Settings",
		"Email Account",
		"Email Template",
		"Email Domain",
	}
)

# Business documents are listed explicitly so the intent is documented and
# so a doctype can be moved between the two sets without guessing.  A
# doctype absent from BOTH sets is still treated as business (5 years).
BUSINESS_DOCTYPES = frozenset(
	{
		"Sales Order",
		"Sales Order Item",
		"Sales Invoice",
		"Quotation",
		"Delivery Note",
		"Packing Slip",
		"Purchase Invoice",
		"Payment Entry",
		"Journal Entry",
		"Stock Entry",
		"Material Request",
		"Production Plan",
		"Project",
		"Job Card",
		"Work Order",
		"Rejection Entry",
		"Bank Transaction",
		"Bank Statement Import Log",
		"Customer",
		"Contact",
		"Address",
		"Supplier",
		"Employee",
		"User",
		"Item",
		"Item Price",
		"BOM",
		"UOM",
		"Price List",
		"Tax Category",
		"Drawing Details",
		"Graphics Work",
		"Supplied Inward Cylinder",
		"Website Item",
		"Supplier Quotation",
		"Communication",
	}
)

# Rows removed per DELETE statement.  Keeps each transaction small so the
# daily job cannot hold a long lock or build a huge undo log.
CHUNK_SIZE = 1000


def retention_days(doctype: str) -> int:
	"""The window a doctype's Deleted Document rows are kept for.

	Pure.  Unknown doctypes get the long business window so a newly added
	doctype never starts losing its history by accident.
	"""
	if doctype in MACHINE_DOCTYPES:
		return MACHINE_RETENTION_DAYS
	return BUSINESS_RETENTION_DAYS


def retention_for_site(doctype: str, conf: dict | None = None) -> int:
	"""`retention_days()` with the site_config overrides applied."""
	conf = conf if conf is not None else (frappe.conf or {})
	if doctype in MACHINE_DOCTYPES:
		return int(
			conf.get("deleted_document_machine_retention_days") or MACHINE_RETENTION_DAYS
		)
	return int(
		conf.get("deleted_document_business_retention_days") or BUSINESS_RETENTION_DAYS
	)


def expired_doctypes(rows: list[dict], now, conf: dict | None = None) -> list[str]:
	"""Pure: the Deleted Document names that are past their window.

	`rows` are dicts with `name`, `deleted_doctype` and `creation`.
	"""
	from datetime import datetime

	expired = []
	for row in rows:
		creation = row.get("creation")
		if not isinstance(creation, datetime):
			continue
		days = retention_for_site(row.get("deleted_doctype") or "", conf)
		if creation < now - timedelta(days=days):
			expired.append(row["name"])
	return expired


def prune_deleted_documents(dry_run: bool = False) -> dict:
	"""Remove expired `tabDeleted Document` rows.  Scheduled daily.

	Never touches `tabVersion` or `tabComment`.
	"""
	from datetime import datetime

	if not frappe.db.table_exists("Deleted Document"):
		return {"skipped": "Deleted Document table not present"}

	now = frappe.utils.now_datetime()
	conf = frappe.conf or {}

	rows = frappe.db.sql(
		"SELECT name, deleted_doctype, creation FROM `tabDeleted Document`", as_dict=True
	)
	expired = expired_doctypes(rows, now, conf)

	by_doctype: dict[str, int] = {}
	for row in rows:
		if row["name"] in set(expired):
			by_doctype[row["deleted_doctype"]] = by_doctype.get(row["deleted_doctype"], 0) + 1

	deleted = 0
	if expired and not dry_run:
		for i in range(0, len(expired), CHUNK_SIZE):
			chunk = expired[i : i + CHUNK_SIZE]
			placeholders = ", ".join(["%s"] * len(chunk))
			frappe.db.sql(
				f"DELETE FROM `tabDeleted Document` WHERE name IN ({placeholders})", tuple(chunk)
			)
			deleted += len(chunk)
			frappe.db.commit()

	if expired and not dry_run:
		frappe.logger().info(
			"deleted_document_retention: removed %d Deleted Document row(s) past their "
			"retention window (%s)",
			deleted,
			", ".join(f"{k}={v}" for k, v in sorted(by_doctype.items(), key=lambda kv: -kv[1])),
		)

	return {
		"rows_in_table": len(rows),
		"expired": len(expired),
		"deleted": deleted,
		"by_doctype": by_doctype,
		"machine_retention_days": int(
			conf.get("deleted_document_machine_retention_days") or MACHINE_RETENTION_DAYS
		),
		"business_retention_days": int(
			conf.get("deleted_document_business_retention_days") or BUSINESS_RETENTION_DAYS
		),
		"dry_run": dry_run,
	}
