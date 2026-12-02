"""Report tools: inventory, inspect, and run existing reports.

Reading reports is safe — they are already deployed. The interesting part is
finding *duplicates*, because the dispatch family has six near-identical
reports and the agent should consolidate rather than add a seventh.
"""

from __future__ import annotations

import difflib

import frappe

from ..guard import guarded
from ..utils import as_int, as_json, fail, ok

MAX_RUN_ROWS = 5000

REPORT_FIELDS = (
	"name",
	"report_name",
	"ref_doctype",
	"report_type",
	"module",
	"is_standard",
	"disabled",
	"prepared_report",
	"add_total_row",
)


def _similarity(a: str, b: str) -> float:
	return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


@frappe.whitelist(methods=["GET"])
@guarded
def report_inventory(
	ref_doctype: str | None = None,
	report_type: str | None = None,
	include_disabled: int = 0,
	limit: int = 500,
) -> dict:
	"""List reports, grouped by the doctype they report on."""
	filters: dict = {}
	if ref_doctype:
		filters["ref_doctype"] = ref_doctype
	if report_type:
		filters["report_type"] = report_type
	if not as_int(include_disabled):
		filters["disabled"] = 0

	rows = frappe.get_all(
		"Report",
		filters=filters,
		fields=list(REPORT_FIELDS),
		order_by="ref_doctype asc, report_name asc",
		limit=min(max(as_int(limit, 500), 1), 2000),
	)

	families: dict[str, list[str]] = {}
	types: dict[str, int] = {}
	for row in rows:
		families.setdefault(row.get("ref_doctype") or "(none)", []).append(row["name"])
		key = row.get("report_type") or "?"
		types[key] = types.get(key, 0) + 1

	return ok(
		count=len(rows),
		by_type=types,
		families={k: len(v) for k, v in sorted(families.items(), key=lambda kv: -len(kv[1]))},
		reports=rows,
	)


@frappe.whitelist(methods=["GET"])
@guarded
def get_report(name: str) -> dict:
	"""Full definition of one report, including its SQL."""
	if not frappe.db.exists("Report", name):
		names = frappe.get_all("Report", pluck="name", limit=2000)
		return fail(
			f"Unknown report {name!r}.",
			suggestions=difflib.get_close_matches(name, names, n=5, cutoff=0.5),
		)

	doc = frappe.get_doc("Report", name)
	payload = {
		"name": doc.name,
		"ref_doctype": doc.ref_doctype,
		"report_type": doc.report_type,
		"module": doc.module,
		"is_standard": doc.is_standard,
		"disabled": doc.disabled,
		"add_total_row": doc.add_total_row,
	}
	if doc.report_type == "Query Report":
		payload["query"] = doc.query
	elif doc.report_type == "Script Report":
		payload["python_module"] = frappe.scrub(doc.name).replace("_", "_")
		payload["note"] = (
			"Script reports live in the app tree as .py and .js files; "
			"the Report record only registers them."
		)
	return ok(**payload)


@frappe.whitelist(methods=["GET"])
@guarded
def run_report(
	name: str, filters: str | dict | None = None, max_rows: int = 500
) -> dict:
	"""Execute an existing report exactly as the Desk would."""
	from frappe.desk.query_report import run as _run

	if not frappe.db.exists("Report", name):
		return fail(f"Unknown report {name!r}.")

	row_cap = min(max(as_int(max_rows, 500), 1), MAX_RUN_ROWS)
	parsed_filters = as_json(filters, {}) or {}

	try:
		data = _run(report_name=name, filters=parsed_filters)
	except Exception as exc:  # noqa: BLE001 - report code can raise anything
		return fail(f"Report {name!r} failed: {exc}")

	result = data.get("result") or []
	truncated = len(result) > row_cap
	if truncated:
		result = result[:row_cap]

	return ok(
		report=name,
		columns=data.get("columns") or [],
		rows=result,
		row_count=len(result),
		truncated=truncated,
		chart=data.get("chart"),
		report_summary=data.get("report_summary"),
		message=data.get("message"),
	)


@frappe.whitelist(methods=["GET"])
@guarded
def duplicate_reports(ref_doctype: str | None = None, threshold: float = 0.7) -> dict:
	"""Groups of reports whose names are near-identical.

	Use before creating a new report: if a 0.7-similar report already exists,
	improve it in a PR instead of adding another one.
	"""
	rows = frappe.get_all(
		"Report",
		filters={"ref_doctype": ref_doctype} if ref_doctype else {},
		fields=["name", "ref_doctype", "report_type"],
		limit=2000,
	)

	groups: dict[str, list[dict]] = {}
	for row in rows:
		groups.setdefault(row.get("ref_doctype") or "(none)", []).append(row)

	cutoff = float(threshold or 0.7)
	clusters = []
	for family, items in groups.items():
		if len(items) < 2:
			continue
		seen: set[str] = set()
		for index, left in enumerate(items):
			if left["name"] in seen:
				continue
			cluster = [left["name"]]
			for right in items[index + 1 :]:
				if right["name"] in seen:
					continue
				if _similarity(left["name"], right["name"]) >= cutoff:
					cluster.append(right["name"])
					seen.add(right["name"])
			if len(cluster) > 1:
				seen.add(left["name"])
				clusters.append({"ref_doctype": family, "reports": cluster})

	clusters.sort(key=lambda c: -len(c["reports"]))
	return ok(count=len(clusters), clusters=clusters)
