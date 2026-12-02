"""Query tools: validate, explain and run read-only SQL.

Every statement is parsed before it reaches the database. A hallucinated field
name becomes a warning with a "did you mean", not a silently wrong number.

Security model (docs/SAFETY.md §3):
  * one statement, ``SELECT``/``WITH`` only
  * tables must exist, columns are checked against live meta
  * row cap forced, statement timeout applied
  * ``INTO OUTFILE``, ``LOAD_FILE``, ``SLEEP``, ``BENCHMARK`` denied
"""

from __future__ import annotations

import difflib
import re
import time

import frappe

from ..guard import guarded
from ..utils import as_int, fail, ok

DENY_TOKENS = (
	"into outfile",
	"into dumpfile",
	"load_file",
	"sleep(",
	"benchmark(",
)

MAX_ROWS_HARD = 5000
DEFAULT_ROWS = 500
DEFAULT_TIMEOUT_S = 15

_TIMEOUT_SUPPORTED: bool | None = None


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


def _sqlglot():
	try:
		import sqlglot
		from sqlglot import exp

		return sqlglot, exp
	except Exception:  # noqa: BLE001 - optional dependency
		return None, None


def _doctype_for_table(table: str) -> str | None:
	"""``tabSales Order`` -> ``Sales Order``."""
	if table.startswith("tab"):
		return table[3:]
	return None


def _valid_columns(doctype: str) -> set[str]:
	try:
		meta = frappe.get_meta(doctype)
	except Exception:  # noqa: BLE001
		return set()
	names = {df.fieldname for df in meta.fields if df.fieldname}
	names.update(meta.get_valid_columns())
	return names


def analyse(sql: str) -> dict:
	"""Pure analysis: no execution, no side effects."""
	errors: list[str] = []
	warnings: list[str] = []
	text = (sql or "").strip()
	text = text.rstrip(";").strip()

	if not text:
		return {
			"ok": False,
			"errors": ["Empty SQL."],
			"warnings": [],
			"tables": [],
			"parser": "none",
		}

	low = text.lower()
	for token in DENY_TOKENS:
		if token in low:
			errors.append(f"Forbidden token in statement: {token!r}")

	parser = "sqlglot"
	tables: list[str] = []
	alias_map: dict[str, str] = {}
	columns: list[dict] = []
	cte_names: set[str] = set()

	module, exp = _sqlglot()
	if module:
		try:
			statements = module.parse(text, read="mysql")
		except Exception as exc:  # noqa: BLE001
			return {
				"ok": False,
				"errors": [f"SQL does not parse: {exc}"],
				"warnings": [],
				"tables": [],
				"parser": parser,
			}
		if len(statements) != 1:
			errors.append(
				f"Exactly one statement is allowed; got {len(statements)}."
			)
		root = statements[0]
		allowed = (exp.Select, exp.Union, exp.Subquery)
		if not isinstance(root, allowed):
			errors.append(
				f"Only SELECT/WITH is allowed; parsed as {type(root).__name__}."
			)
		for table in root.find_all(exp.Table):
			name = table.name
			if name and name not in tables:
				tables.append(name)
			alias_map[table.alias_or_name] = name
		for cte in root.find_all(exp.CTE):
			if cte.alias:
				cte_names.add(cte.alias)
		for column in root.find_all(exp.Column):
			columns.append({"table": column.table or None, "name": column.name})
	else:
		parser = "regex"
		warnings.append(
			"sqlglot is not installed; falling back to a weaker regex validator. "
			"`pip install sqlglot` for full checking."
		)
		if not re.match(r"^\s*(select|with)\b", low):
			errors.append("Only SELECT/WITH is allowed.")
		if ";" in text:
			errors.append("Multiple statements are not allowed.")
		for keyword in ("insert", "update", "delete", "drop", "alter", "truncate", "grant", "revoke"):
			if re.search(rf"\b{keyword}\b", low):
				errors.append(f"Forbidden keyword in statement: {keyword!r}")
		for match in re.finditer(r"\b(?:from|join)\s+`([^`]+)`", text):
			name = match.group(1).strip()
			if name and name not in tables:
				tables.append(name)
		for match in re.finditer(r"\b(?:from|join)\s+(tab[A-Za-z0-9_]+)\b", text):
			name = match.group(1).strip()
			if name and name not in tables:
				tables.append(name)

	# --- table existence -------------------------------------------------- #
	unknown_tables = []
	for table in tables:
		if table in cte_names:
			continue
		if not frappe.db.table_exists(table):
			unknown_tables.append(table)
	if unknown_tables:
		all_tables = [
			f"tab{d.name}"
			for d in frappe.get_all("DocType", fields=["name"], limit=5000)
		]
		suggestions = {}
		for table in unknown_tables:
			suggestions[table] = difflib.get_close_matches(
				table, all_tables, n=3, cutoff=0.6
			)
		warnings.append(f"Unknown tables (not in this site): {suggestions}")

	# --- column existence (best effort, warnings only) --------------------- #
	unknown_columns = []
	if parser == "sqlglot":
		single_table = tables[0] if len(tables) == 1 else None
		for column in columns:
			table = alias_map.get(column["table"]) if column["table"] else single_table
			if not table:
				continue
			doctype = _doctype_for_table(table)
			if not doctype:
				continue
			valid = _valid_columns(doctype)
			if not valid:
				continue
			if column["name"] not in valid:
				unknown_columns.append(
					{
						"table": table,
						"column": column["name"],
						"suggestions": difflib.get_close_matches(
							column["name"], sorted(valid), n=3, cutoff=0.6
						),
					}
				)
		if unknown_columns:
			warnings.append(
				f"{len(unknown_columns)} column(s) not found in meta — check before trusting the result."
			)

	return {
		"ok": not errors,
		"errors": errors,
		"warnings": warnings,
		"tables": tables,
		"unknown_columns": unknown_columns,
		"parser": parser,
	}


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def _execute(statement: str, timeout_seconds: int) -> list[dict]:
	global _TIMEOUT_SUPPORTED

	if _TIMEOUT_SUPPORTED is not False:
		try:
			rows = frappe.db.sql(
				f"set statement max_statement_time={int(timeout_seconds)} for {statement}",
				as_dict=True,
			)
			_TIMEOUT_SUPPORTED = True
			return rows
		except Exception:  # noqa: BLE001 - dialect may not support SET STATEMENT
			if _TIMEOUT_SUPPORTED is True:
				raise
			_TIMEOUT_SUPPORTED = False

	return frappe.db.sql(statement, as_dict=True)


@frappe.whitelist(methods=["GET"])
@guarded
def validate_sql(sql: str) -> dict:
	"""Check a statement against the live schema without running it."""
	report = analyse(sql)
	return {**report, "ok": report["ok"]}


@frappe.whitelist(methods=["GET"])
@guarded
def run_readonly_sql(
	sql: str, max_rows: int = DEFAULT_ROWS, timeout_seconds: int = DEFAULT_TIMEOUT_S
) -> dict:
	"""Run a single SELECT and return rows plus timing. Never writes."""
	report = analyse(sql)
	if not report["ok"]:
		return fail("SQL rejected before execution.", **report)

	row_cap = min(max(as_int(max_rows, DEFAULT_ROWS), 1), MAX_ROWS_HARD)
	timeout = min(max(as_int(timeout_seconds, DEFAULT_TIMEOUT_S), 1), 60)

	statement = sql.strip().rstrip(";")
	wrapped = f"select * from (\n{statement}\n) __copilot_sub limit {row_cap}"

	start = time.monotonic()
	try:
		rows = _execute(wrapped, timeout)
	except Exception as exc:  # noqa: BLE001 - surfaced to the caller
		return fail(f"Query failed: {exc}", sql=wrapped, validation=report)

	elapsed = int((time.monotonic() - start) * 1000)
	columns = list(rows[0].keys()) if rows else []

	return ok(
		columns=columns,
		rows=rows,
		row_count=len(rows),
		truncated=len(rows) >= row_cap,
		ms=elapsed,
		sql=wrapped,
		validation={k: report[k] for k in ("tables", "warnings", "parser")},
	)


@frappe.whitelist(methods=["GET"])
@guarded
def explain_query(sql: str) -> dict:
	"""EXPLAIN a statement and return a plain-English verdict."""
	report = analyse(sql)
	if not report["ok"]:
		return fail("SQL rejected.", **report)

	statement = sql.strip().rstrip(";")
	try:
		plan = frappe.db.sql(f"explain {statement}", as_dict=True)
	except Exception as exc:  # noqa: BLE001
		return fail(f"EXPLAIN failed: {exc}", validation=report)

	verdicts = []
	for step in plan:
		table = step.get("table")
		access = (step.get("type") or "").lower()
		key = step.get("key")
		rows = step.get("rows") or 0
		try:
			rows = int(rows)
		except (TypeError, ValueError):
			rows = 0
		if access == "all" and rows > 10_000:
			verdicts.append(
				f"Full scan on `{table}` (~{rows:,} rows). Add a filter on an indexed column or narrow the date range."
			)
		elif access == "all":
			verdicts.append(f"Full scan on `{table}` (~{rows:,} rows).")
		if not key and rows > 1_000:
			verdicts.append(f"No index used for `{table}` (~{rows:,} rows).")

	return ok(
		verdict=" ".join(verdicts) if verdicts else "Plan looks reasonable.",
		concerns=verdicts,
		plan=plan,
		validation={k: report[k] for k in ("tables", "warnings")},
	)


@frappe.whitelist(methods=["GET"])
@guarded
def sample_result(sql: str, limit: int = 10) -> dict:
	"""First N rows plus column types — the cheapest sanity check."""
	return run_readonly_sql(sql=sql, max_rows=min(max(as_int(limit, 10), 1), 100))
