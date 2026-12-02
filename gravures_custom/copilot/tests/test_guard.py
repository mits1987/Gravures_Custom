"""Tests for the Copilot safety gate and the SQL analyser.

Run on a bench:

    bench --site krunal_test run-tests --module gravures_custom.copilot.tests.test_guard

These tests are deliberately conservative: they assert that dangerous things
are *refused*, and that dry runs write nothing. A green run is a prerequisite
for enabling Copilot on any site (docs/SAFETY.md §6).
"""

import frappe
from frappe.tests import UnitTestCase

from .. import guard
from ..tools import query


class TestGuard(UnitTestCase):
	def test_transactional_doctypes_are_denied(self):
		for doctype in (
			"Sales Order",
			"Sales Invoice",
			"GL Entry",
			"Stock Ledger Entry",
			"Job Card",
			"Work Order",
			"Payment Entry",
			"Stock Entry",
		):
			with self.assertRaises(guard.CopilotDenied, msg=doctype):
				guard.assert_artifact_doctype(doctype)

	def test_unlisted_doctypes_are_denied(self):
		for doctype in ("DocType", "User", "Role", "Module Def", "System Settings"):
			with self.assertRaises(guard.CopilotDenied, msg=doctype):
				guard.assert_artifact_doctype(doctype)

	def test_allowlisted_doctypes_pass(self):
		for doctype in sorted(guard.ARTIFACT_DOCTYPES):
			guard.assert_artifact_doctype(doctype)

	def test_permission_query_script_type_is_denied(self):
		with self.assertRaises(guard.CopilotDenied):
			guard.assert_script_type("Permission Query")

	def test_allowed_server_script_types_pass(self):
		for script_type in sorted(guard.SERVER_SCRIPT_TYPES):
			guard.assert_script_type(script_type)

	def test_dry_run_writes_nothing(self):
		name = "ZZTEST Copilot Dry Run"
		result = guard.create_if_absent(
			"Report",
			{
				"report_name": name,
				"ref_doctype": "Sales Order",
				"report_type": "Query Report",
				"query": "select 1",
				"module": "Gravures Custom",
			},
			dry_run=1,
		)
		self.assertTrue(result["dry_run"])
		self.assertFalse(frappe.db.exists("Report", name))

	def test_existing_record_is_refused(self):
		existing = frappe.get_all("Report", pluck="name", limit=1)
		if not existing:
			self.skipTest("no reports on this site")
		with self.assertRaises(guard.CopilotDenied):
			guard.assert_absent("Report", {"report_name": existing[0]})

	def test_incomplete_identity_is_refused(self):
		with self.assertRaises(guard.CopilotDenied):
			guard.assert_absent("Custom Field", {"dt": "Sales Order"})

	def test_enabled_flag_is_read_as_a_string(self):
		# `bench set-config` stores "0"/"1" as strings.
		self.assertFalse(guard._truthy("0"))
		self.assertFalse(guard._truthy(None))
		self.assertTrue(guard._truthy("1"))
		self.assertTrue(guard._truthy(1))


class TestSqlAnalysis(UnitTestCase):
	def test_select_is_allowed(self):
		result = query.analyse(
			"select name, custom_jobtype from `tabSales Order` where docstatus = 1"
		)
		self.assertTrue(result["ok"], result["errors"])

	def test_update_is_rejected(self):
		self.assertFalse(query.analyse("update `tabSales Order` set status = 'X'")["ok"])

	def test_delete_is_rejected(self):
		self.assertFalse(query.analyse("delete from `tabSales Order`")["ok"])

	def test_drop_is_rejected(self):
		self.assertFalse(query.analyse("drop table `tabSales Order`")["ok"])

	def test_multi_statement_is_rejected(self):
		self.assertFalse(query.analyse("select 1; select 2")["ok"])

	def test_unknown_table_is_rejected(self):
		self.assertFalse(query.analyse("select * from `tabSales Ordrs`")["ok"])

	def test_outfile_is_rejected(self):
		self.assertFalse(
			query.analyse("select * from `tabSales Order` into outfile '/tmp/x'")["ok"]
		)

	def test_wrong_jobtype_spelling_is_a_warning(self):
		# The classic trap: custom_job_type exists everywhere except Sales Order.
		result = query.analyse("select custom_job_type from `tabSales Order`")
		self.assertTrue(result["ok"])
		self.assertTrue(
			result["unknown_columns"],
			"expected a warning for custom_job_type on Sales Order",
		)
		suggestions = result["unknown_columns"][0]["suggestions"]
		self.assertIn("custom_jobtype", suggestions)

	def test_correct_jobtype_spelling_is_clean(self):
		result = query.analyse("select custom_jobtype from `tabSales Order`")
		self.assertTrue(result["ok"])
		self.assertFalse(result["unknown_columns"])

	def test_join_on_sales_order_and_job_card(self):
		result = query.analyse(
			"""
			select so.name, jc.name
			from `tabSales Order` so
			join `tabJob Card` jc on jc.work_order = so.name
			where so.custom_closed is not null
			"""
		)
		self.assertTrue(result["ok"], result["errors"])
