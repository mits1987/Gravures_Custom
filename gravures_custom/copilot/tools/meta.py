"""Meta tools: understand the schema before writing any query.

These are the tools the agent should call first, always. Guessing a field name
is the single most common cause of a wrong number.
"""

from __future__ import annotations

import difflib

import frappe

from ..guard import guarded
from ..utils import as_int, fail, ok

FIELD_INDEX_KEY = "copilot:field_index:v1"
FIELD_INDEX_TTL = 3600

LAYOUT_FIELDS = frozenset(
	{"Section Break", "Column Break", "Tab Break", "Fold", "Heading", "Button"}
)


def _cache():
	"""``frappe.cache`` is callable on some versions and an object on others."""
	cache = frappe.cache
	return cache() if callable(cache) else cache


def _field_index() -> list[dict]:
	"""Every field on every doctype, cached. ~15k rows, built in one query."""
	cache = _cache()
	cached = cache.get_value(FIELD_INDEX_KEY)
	if cached:
		return cached

	rows = frappe.db.sql(
		"""
		select parent as doctype, fieldname, label, fieldtype, options, 0 as is_custom
		  from `tabDocField`
		union all
		select dt as doctype, fieldname, label, fieldtype, options, 1 as is_custom
		  from `tabCustom Field`
		""",
		as_dict=True,
	)
	cache.set_value(FIELD_INDEX_KEY, rows, expires_in_sec=FIELD_INDEX_TTL)
	return rows


def _suggest(value: str, pool, limit: int = 5) -> list[str]:
	return difflib.get_close_matches(value, list(pool), n=limit, cutoff=0.6)


@frappe.whitelist(methods=["GET"])
@guarded
def describe_doctype(doctype: str, include_layout: int = 0) -> dict:
	"""Fields, links, child tables and permissions for one doctype.

	Args:
	    doctype: Exact DocType name, e.g. "Sales Order".
	    include_layout: 1 to include Section/Column/Tab breaks (default 0).
	"""
	if not doctype:
		return fail("doctype is required")

	if not frappe.db.exists("DocType", doctype):
		names = [d.name for d in frappe.get_all("DocType", fields=["name"], limit=5000)]
		return fail(
			f"Unknown DocType {doctype!r}.",
			suggestions=_suggest(doctype, names),
		)

	meta = frappe.get_meta(doctype)
	show_layout = bool(as_int(include_layout))

	fields = []
	for df in meta.fields:
		if not show_layout and df.fieldtype in LAYOUT_FIELDS:
			continue
		item = {
			"fieldname": df.fieldname,
			"label": df.label,
			"fieldtype": df.fieldtype,
			"options": df.options,
			"reqd": bool(df.reqd),
			"read_only": bool(df.read_only),
			"default": df.default,
			"in_list_view": bool(df.in_list_view),
			"in_standard_filter": bool(df.in_standard_filter),
			"description": df.description,
		}
		if df.fieldtype == "Select" and df.options:
			item["select_options"] = [o for o in df.options.split("\n") if o.strip()]
		if df.fieldtype in ("Table", "Table MultiSelect"):
			item["child_doctype"] = df.options
		if df.fieldtype == "Link":
			item["link_to"] = df.options
		fields.append(item)

	index = _field_index()
	linked_by = [
		{"doctype": r["doctype"], "fieldname": r["fieldname"]}
		for r in index
		if r.get("fieldtype") == "Link" and r.get("options") == doctype
	]

	return ok(
		doctype=doctype,
		module=meta.module,
		is_submittable=bool(meta.is_submittable),
		is_child_table=bool(meta.istable),
		is_single=bool(meta.issingle),
		title_field=meta.title_field,
		autoname=meta.autoname,
		search_fields=meta.search_fields,
		field_count=len(fields),
		fields=fields,
		child_tables=[
			f["fieldname"] for f in fields if f["fieldtype"] in ("Table", "Table MultiSelect")
		],
		linked_by=linked_by[:50],
	)


@frappe.whitelist(methods=["GET"])
@guarded
def search_fields(query: str, limit: int = 20, doctype: str | None = None) -> dict:
	"""Find a field by name or label across every doctype.

	Use this when a field name is uncertain — e.g. ``jobtype`` finds both
	``custom_jobtype`` (Sales Order) and ``custom_job_type`` (Job Card).
	"""
	q = (query or "").strip().lower()
	if len(q) < 2:
		return fail("query must be at least 2 characters")

	rows = _field_index()
	scored = []
	for r in rows:
		if doctype and r.get("doctype") != doctype:
			continue
		fieldname = (r.get("fieldname") or "").lower()
		label = (r.get("label") or "").lower()
		if q == fieldname or q == label:
			score = 100
		elif fieldname.startswith(q) or label.startswith(q):
			score = 80
		elif q in fieldname or q in label:
			score = 60
		else:
			continue
		scored.append((score, r))

	scored.sort(key=lambda pair: (-pair[0], pair[1].get("doctype") or ""))
	limit = min(max(as_int(limit, 20), 1), 100)
	matches = [
		{
			"doctype": r["doctype"],
			"fieldname": r["fieldname"],
			"label": r.get("label"),
			"fieldtype": r.get("fieldtype"),
			"options": r.get("options"),
			"is_custom": bool(r.get("is_custom")),
		}
		for _, r in scored[:limit]
	]

	payload = {"query": query, "count": len(scored), "matches": matches}
	if not matches:
		payload["suggestions"] = _suggest(
			query, {r.get("fieldname") or "" for r in rows}, limit=8
		)
	return ok(**payload)


@frappe.whitelist(methods=["GET"])
@guarded
def link_map(doctype: str) -> dict:
	"""Outgoing and incoming Link relationships — how to join this doctype safely."""
	if not frappe.db.exists("DocType", doctype):
		return fail(f"Unknown DocType {doctype!r}.")

	meta = frappe.get_meta(doctype)
	outgoing = [
		{"fieldname": df.fieldname, "label": df.label, "links_to": df.options}
		for df in meta.fields
		if df.fieldtype == "Link" and df.options
	]

	index = _field_index()
	incoming = [
		{"doctype": r["doctype"], "fieldname": r["fieldname"], "label": r.get("label")}
		for r in index
		if r.get("fieldtype") == "Link" and r.get("options") == doctype
	]

	return ok(doctype=doctype, outgoing=outgoing, incoming=incoming)


@frappe.whitelist(methods=["GET"])
@guarded
def export_meta_signature() -> str:
	"""Deterministic fingerprint of every field and property setter.

	Used by the rebuild-from-scratch test (ADR-011): dump this on production and
	on a freshly migrated site, then ``diff`` the two files. Zero diff means the
	fixtures are complete.

	Returns a JSON *string* (sorted keys) so ``bench execute`` prints something
	you can diff directly::

	    bench --site krunal_test execute \\
	        gravures_custom.copilot.tools.meta.export_meta_signature > prod.json
	"""
	import json

	fields: dict[str, list] = {}
	for row in _field_index():
		fields.setdefault(row["doctype"], []).append(
			[
				row.get("fieldname"),
				row.get("fieldtype"),
				row.get("options") or "",
				1 if row.get("is_custom") else 0,
			]
		)
	for doctype in fields:
		fields[doctype].sort(key=lambda item: (item[0] or "", item[1] or ""))

	setters: dict[str, list] = {}
	for row in frappe.get_all(
		"Property Setter",
		fields=["doc_type", "field_name", "property", "value"],
		limit=100_000,
	):
		setters.setdefault(row["doc_type"], []).append(
			[row.get("field_name") or "", row.get("property") or "", row.get("value") or ""]
		)
	for doctype in setters:
		setters[doctype].sort()

	return json.dumps(
		{"fields": fields, "property_setters": setters},
		sort_keys=True,
		indent=1,
		ensure_ascii=False,
	)
