"""Artifact tools: create reports, charts, cards and customizations.

Everything here is **create-only** and goes through ``guard.create_if_absent``.
There is no update, delete, submit or cancel helper in this module, by design
(see docs/SAFETY.md R2/R3). ``dry_run`` defaults to 1 on every tool.
"""

from __future__ import annotations

import json

import frappe

from ..guard import (
	ARTIFACT_DOCTYPES,
	assert_artifact_doctype,
	assert_fixture_write_allowed,
	assert_script_type,
	create_if_absent,
	guarded,
)
from .query import analyse
from ..utils import as_int, as_json, fail, ok

DEFAULT_MODULE = "Gravures Custom"


def _clean(doctype: str, values: dict, keep_name: bool = False) -> dict:
	"""Keep only real fieldnames, and drop empty values."""
	meta = frappe.get_meta(doctype)
	valid = {df.fieldname for df in meta.fields if df.fieldname}
	cleaned = {}
	unknown = []
	for key, value in values.items():
		if key in ("doctype", "owner", "creation", "modified"):
			continue
		if key == "name" and not keep_name:
			continue
		if key not in valid:
			unknown.append(key)
			continue
		if value in (None, ""):
			continue
		cleaned[key] = value
	if unknown:
		cleaned["__unknown_keys"] = unknown
	return cleaned


def _create(doctype: str, values: dict, dry_run, keep_name: bool = False) -> dict:
	payload = _clean(doctype, values, keep_name=keep_name)
	unknown = payload.pop("__unknown_keys", [])
	if unknown:
		return fail(
			f"Unknown fields for {doctype}: {', '.join(unknown)}",
			hint="Call describe_doctype first.",
		)
	result = create_if_absent(doctype, payload, dry_run=dry_run)
	if isinstance(result, dict):
		result.setdefault("doctype", doctype)
	return result


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #


@frappe.whitelist(methods=["POST"])
@guarded
def create_query_report(
	report_name: str,
	ref_doctype: str,
	query: str,
	module: str = DEFAULT_MODULE,
	dry_run: int = 1,
) -> dict:
	"""Create a Query Report from validated SQL. Creates only; never edits.

	Script Reports are deliberately not supported here: their ``.py``/``.js``
	files must be committed in a PR, which is the point of this project.
	"""
	report = analyse(query)
	if not report["ok"]:
		return fail("SQL did not validate; report not created.", **report)

	return _create(
		"Report",
		{
			"report_name": report_name,
			"ref_doctype": ref_doctype,
			"report_type": "Query Report",
			"query": query.strip().rstrip(";"),
			"module": module,
			"is_standard": 0,
			"disabled": 0,
		},
		dry_run,
	)


# --------------------------------------------------------------------------- #
# Dashboards
# --------------------------------------------------------------------------- #


@frappe.whitelist(methods=["POST"])
@guarded
def create_number_card(label: str, values: str | dict | None = None, dry_run: int = 1) -> dict:
	"""Create a Number Card. ``values`` is a JSON dict of Number Card fields."""
	extra = as_json(values, {}) or {}
	return _create("Number Card", {"label": label, **extra, "is_public": 1}, dry_run)


@frappe.whitelist(methods=["POST"])
@guarded
def create_dashboard_chart(
	chart_name: str, values: str | dict | None = None, dry_run: int = 1
) -> dict:
	"""Create a Dashboard Chart. Prefer ``chart_type="Report"`` over duplicating SQL."""
	extra = as_json(values, {}) or {}
	return _create("Dashboard Chart", {"chart_name": chart_name, **extra, "is_public": 1}, dry_run)


@frappe.whitelist(methods=["POST"])
@guarded
def add_to_dashboard(dashboard_name: str, chart_name: str, dry_run: int = 1) -> dict:
	"""Attach an existing chart to an existing dashboard.

	This is the one place we must modify an existing document. It is therefore
	refused unless ``dry_run=0`` **and** the chart is already a child of that
	dashboard — otherwise the agent must propose the change as a PR.
	"""
	if as_int(dry_run, 1):
		return ok(
			dry_run=True,
			note="Modifying an existing Dashboard requires a PR. See docs/SAFETY.md R2.",
			dashboard=dashboard_name,
			chart=chart_name,
		)
	return fail(
		"add_to_dashboard is not permitted: it would modify an existing record. "
		"Create a new dashboard, or raise a PR against the fixture.",
	)


# --------------------------------------------------------------------------- #
# Customizations
# --------------------------------------------------------------------------- #


@frappe.whitelist(methods=["POST"])
@guarded
def add_custom_field(
	dt: str,
	fieldname: str,
	label: str,
	fieldtype: str,
	options: str = "",
	module: str = DEFAULT_MODULE,
	insert_after: str = "",
	dry_run: int = 1,
) -> dict:
	"""Add a Custom Field. The fieldname must start with ``custom_``."""
	if not fieldname.startswith("custom_"):
		return fail("Custom field names must start with `custom_`.")

	values = {
		"dt": dt,
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"options": options,
		"module": module,
	}
	if insert_after:
		values["insert_after"] = insert_after
	return _create("Custom Field", values, dry_run)


@frappe.whitelist(methods=["POST"])
@guarded
def add_property_setter(
	doc_type: str,
	field_name: str,
	property: str,
	value: str,
	property_type: str = "Data",
	module: str = DEFAULT_MODULE,
	dry_run: int = 1,
) -> dict:
	"""Add a Property Setter. Refuses if the target field does not exist."""
	if not frappe.db.exists("DocType", doc_type):
		return fail(f"Unknown DocType {doc_type!r}.")
	meta = frappe.get_meta(doc_type)
	if field_name and not meta.has_field(field_name):
		return fail(
			f"{doc_type} has no field {field_name!r}.",
			hint="Call describe_doctype to list the real fields.",
		)

	return _create(
		"Property Setter",
		{
			"doc_type": doc_type,
			"field_name": field_name,
			"property": property,
			"value": value,
			"property_type": property_type,
			"module": module,
		},
		dry_run,
	)


@frappe.whitelist(methods=["POST"])
@guarded
def create_client_script(
	name: str,
	dt: str,
	view: str,
	script: str,
	module: str = DEFAULT_MODULE,
	dry_run: int = 1,
) -> dict:
	"""Create a Client Script. A light lint runs before anything is written."""
	if view == "Form" and "frappe.ui.form.on(" not in script:
		return fail("A Form client script must contain `frappe.ui.form.on(`.")
	if view == "List" and "frappe.listview_settings" not in script:
		return fail("A List client script must contain `frappe.listview_settings`.")

	return _create(
		"Client Script",
		{
			"name": name,
			"dt": dt,
			"view": view,
			"script": script,
			"module": module,
			"enabled": 1,
		},
		dry_run,
		keep_name=True,
	)


@frappe.whitelist(methods=["POST"])
@guarded
def create_server_script(
	script_name: str,
	script_type: str,
	script: str,
	reference_doctype: str = "",
	doctype_event: str = "",
	module: str = DEFAULT_MODULE,
	dry_run: int = 1,
) -> dict:
	"""Create a Server Script. Only non-security-sensitive types are allowed."""
	assert_script_type(script_type)
	return _create(
		"Server Script",
		{
			"name": script_name,
			"script_type": script_type,
			"script": script,
			"reference_doctype": reference_doctype,
			"doctype_event": doctype_event,
			"module": module,
			"disabled": 0,
		},
		dry_run,
		keep_name=True,
	)


@frappe.whitelist(methods=["POST"])
@guarded
def create_workspace(
	label: str,
	module: str = DEFAULT_MODULE,
	charts: str | list = None,
	cards: str | list = None,
	shortcuts: str | list = None,
	dry_run: int = 1,
) -> dict:
	"""Create a Workspace with charts, cards, and shortcuts.

	Args:
	    label: Workspace label (used as name)
	    module: Module name
	    charts: List of chart names or JSON string
	    cards: List of number card labels or JSON string
	    shortcuts: List of dicts with type (DocType/Report/Page), name, label or JSON string
	"""
	import json
	charts_list = json.loads(charts) if isinstance(charts, str) else (charts or [])
	cards_list = json.loads(cards) if isinstance(cards, str) else (cards or [])
	shortcuts_list = json.loads(shortcuts) if isinstance(shortcuts, str) else (shortcuts or [])

	blocks = []
	for chart in charts_list:
		blocks.append({"type": "Chart", "name": chart, "col": 12})
	for card in cards_list:
		blocks.append({"type": "Number Card", "name": card, "col": 6})
	for shortcut in shortcuts_list:
		blocks.append({
			"type": shortcut.get("type", "DocType"),
			"name": shortcut.get("name"),
			"label": shortcut.get("label") or shortcut.get("name"),
		})

	return _create(
		"Workspace",
		{
			"label": label,
			"module": module,
			"is_standard": 0,
			"public": 1,
			"blocks": blocks,
		},
		dry_run,
		keep_name=True,
	)


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #


@frappe.whitelist(methods=["POST"])
@guarded
def export_fixture(doctype: str, name: str) -> dict:
	"""Dump one artifact to a standalone JSON file for review and commit.

	Writes to ``fixtures/copilot/`` so existing fixture files are never touched.
	"""
	assert_artifact_doctype(doctype)
	assert_fixture_write_allowed()

	doc = frappe.get_doc(doctype, name)
	payload = doc.as_dict()

	path = frappe.get_app_path(
		"gravures_custom", "fixtures", "copilot", frappe.scrub(doctype)
	)
	frappe.create_folder(path)
	file_path = f"{path}/{frappe.scrub(name)}.json"
	with open(file_path, "w", encoding="utf-8") as handle:
		json.dump(payload, handle, indent=2, default=str, sort_keys=True)

	return ok(path=file_path, doctype=doctype, name=name, doctypes_allowed=sorted(ARTIFACT_DOCTYPES))
