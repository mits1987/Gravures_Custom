"""Hourly reconciliation job for the KG bridge.

The event based flow is the primary mechanism; this job is the safety net.  It
re-pushes failed invoices and picks up Sales Orders that were closed without
the event hook firing (for example while the worker was down).
"""

import frappe

from gravures_custom.bridge import config

MAX_RETRIES = 5


def reconcile_bridge():
	"""Reconcile the bridge target with the source.  Runs hourly."""
	if not config.is_active_source():
		return {"skipped": "bridge not active on this site"}
	if not frappe.db.table_exists("KG Bridge Sync Log"):
		return {"skipped": "KG Bridge Sync Log not created yet"}

	settings = config.get_settings()
	lookback = frappe.utils.cint(settings.reconcile_lookback_days or 30)
	batch = frappe.utils.cint(settings.reconcile_batch_size or 25)
	jobtypes = config.get_jobtypes()
	# hard cutoff: only orders dated on/after this date are ever bridged
	cutoff = config.get_sync_from_date()

	summary = {"retried": 0, "reconciled": 0}

	# 1. retry invoices that previously failed or were refused
	pending = frappe.get_all(
		"KG Bridge Sync Log",
		filters={"status": ["in", ("Failed", "Mismatch")], "entity": "Sales Invoice"},
		fields=["name", "source_docname", "retry_count"],
		order_by="creation desc",
		limit=batch * 3,
	)
	retried_orders = set()
	for row in pending:
		sales_order = row.source_docname
		if not sales_order or sales_order in retried_orders:
			continue
		if frappe.utils.cint(row.retry_count) >= MAX_RETRIES:
			continue
		if not frappe.db.exists("Sales Order", sales_order):
			continue
		frappe.db.set_value(
			"KG Bridge Sync Log", row.name, "retry_count", frappe.utils.cint(row.retry_count) + 1
		)
		frappe.enqueue(
			"gravures_custom.bridge.events.push_closed_sales_order",
			queue="default",
			timeout=900,
			sales_order=sales_order,
		)
		retried_orders.add(sales_order)
		summary["retried"] += 1

	# 2. closed Sales Orders that never produced an invoice on the target
	if not frappe.db.has_column("Sales Order", "custom_jobtype"):
		return summary

	modified_cutoff = frappe.utils.add_days(frappe.utils.nowdate(), -lookback)
	rows = frappe.db.sql(
		"""
		select so.name
		from `tabSales Order` so
		where so.docstatus = 1
		  and so.status = 'Closed'
		  and so.custom_jobtype in %(jobtypes)s
		  and so.transaction_date >= %(cutoff)s
		  and so.modified >= %(modified_cutoff)s
		  and not exists (
			select 1 from `tabKG Bridge Sync Log` l
			where l.source_doctype = 'Sales Order'
			  and l.source_docname = so.name
			  and l.entity = 'Sales Invoice'
			  and l.status in ('Success', 'Skipped')
		  )
		  and not exists (
			select 1 from `tabKG Bridge Sync Log` l2
			where l2.source_doctype = 'Sales Order'
			  and l2.source_docname = so.name
			  and l2.entity = 'Sales Invoice'
			  and l2.status in ('Failed', 'Mismatch')
			  and l2.retry_count >= %(max_retries)s
		  )
		order by so.modified asc
		limit %(limit)s
		""",
		{
			"jobtypes": jobtypes,
			"cutoff": cutoff,
			"modified_cutoff": modified_cutoff,
			"limit": batch,
			"max_retries": MAX_RETRIES,
		},
		as_dict=True,
	)
	for row in rows:
		frappe.enqueue(
			"gravures_custom.bridge.events.push_closed_sales_order",
			queue="default",
			timeout=900,
			sales_order=row.name,
		)
		summary["reconciled"] += 1

	return summary
