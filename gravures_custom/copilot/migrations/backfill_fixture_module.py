"""One-time migration: backfill a blank ``module`` so fixtures export the schema.

**This is not an agent tool.** It has no ``@frappe.whitelist`` and does not use
the Copilot guard, deliberately: it is a human-run developer migration, and it
*does* modify existing records. That is exactly what the agent may never do.

Why it is needed (ADR-011)
--------------------------
``gravures_custom/hooks.py`` exports fixtures filtered by
``module = "Gravures Custom"``. Records created through the Desk UI without a
module — or before the filter was introduced — carry a blank module and are
therefore **not in git**. A fresh bench then loses them.

This script only ever touches records whose ``module`` is **blank**. Records
that already belong to another module (``Accounts``, ``Selling``, …) are
reported but never changed, because reassigning them would export another app's
customizations into this app.

Run
---
Dry run (default) — prints what would change, writes nothing::

    bench --site krunal_test execute \\
        gravures_custom.copilot.migrations.backfill_fixture_module.run \\
        --kwargs "{'apply': 0}"

Apply::

    bench --site krunal_test execute \\
        gravures_custom.copilot.migrations.backfill_fixture_module.run \\
        --kwargs "{'apply': 1}"

Then, and only then::

    bench --site krunal_test export-fixtures
    git add gravures_custom/fixtures && git commit

Verify with a rebuild-from-scratch diff before trusting it.
"""

from __future__ import annotations

import frappe

TARGET_DOCTYPES = ("Custom Field", "Property Setter", "Client Script", "Server Script")
TARGET_MODULE = "Gravures Custom"


def _is_apply(value) -> bool:
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _module_counts(doctype: str) -> dict[str, int]:
	rows = frappe.db.sql(
		f"""
		select coalesce(nullif(module, ''), '(blank)') as module, count(*) as count
		  from `tab{doctype}`
		 group by coalesce(nullif(module, ''), '(blank)')
		 order by count desc
		""",
		as_dict=True,
	)
	return {row["module"]: row["count"] for row in rows}


def _blank_records(doctype: str) -> list[str]:
	return frappe.get_all(
		doctype,
		filters={"module": ("in", ["", None])},
		pluck="name",
		order_by="name asc",
	)


def run(apply=0, module: str = TARGET_MODULE) -> dict:
	apply = _is_apply(apply)
	summary: dict[str, dict] = {}

	for doctype in TARGET_DOCTYPES:
		counts = _module_counts(doctype)
		blanks = _blank_records(doctype)
		summary[doctype] = {
			"by_module": counts,
			"blank": len(blanks),
			"will_set_to": module if apply else f"(dry run) {module}",
			"applied": 0,
		}

		if apply and blanks:
			for name in blanks:
				frappe.db.set_value(doctype, name, "module", module, update_modified=False)
			frappe.db.commit()
			summary[doctype]["applied"] = len(blanks)

	_print_report(summary, apply, module)
	return summary


def _print_report(summary: dict, apply: bool, module: str) -> None:
	mode = "APPLY" if apply else "DRY RUN"
	print(f"\n=== backfill_fixture_module [{mode}] target module = {module!r} ===\n")

	for doctype, data in summary.items():
		print(f"{doctype}")
		for name, count in data["by_module"].items():
			marker = "  <- blank, will be set" if name == "(blank)" else ""
			print(f"    {count:>6}  {name}{marker}")
		if apply:
			print(f"    updated: {data['applied']}")
		print("")

	if not apply:
		print("Nothing was written. Re-run with --kwargs \"{'apply': 1}\" to apply.")
	else:
		print("Done. Now run: bench --site <site> export-fixtures, then commit the diff.")
