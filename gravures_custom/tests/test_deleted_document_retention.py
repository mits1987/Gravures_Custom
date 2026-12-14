"""Tests for the Deleted Document retention window.

Run on a bench:

    bench --site krunal_test run-tests --module gravures_custom.tests.test_deleted_document_retention

The rules under test are the ones the business depends on:

* a machine artefact (scheduled job type, attendance row, ...) is dropped
  after 30 days,
* a business document (Sales Order, Job Card, Payment Entry, ...) is kept
  for 5 years,
* an UNKNOWN doctype is kept for 5 years too - a new doctype must never
  start losing its history by accident.
"""

from datetime import datetime, timedelta

from frappe.tests import UnitTestCase

from ..deleted_document_retention import (
	BUSINESS_DOCTYPES,
	BUSINESS_RETENTION_DAYS,
	MACHINE_DOCTYPES,
	MACHINE_RETENTION_DAYS,
	expired_doctypes,
	retention_days,
	retention_for_site,
)

NOW = datetime(2026, 12, 15, 12, 0, 0)


def _row(name, doctype, days_old):
	return {"name": name, "deleted_doctype": doctype, "creation": NOW - timedelta(days=days_old)}


class TestRetentionWindows(UnitTestCase):
	def test_machine_doctypes_get_the_short_window(self):
		for doctype in (
			"Scheduled Job Type",
			"KG Employee Attendance Shift",
			"Employee Checkin",
			"Property Setter",
			"Error Log",
			"Email Queue",
		):
			self.assertEqual(retention_days(doctype), MACHINE_RETENTION_DAYS, msg=doctype)

	def test_business_doctypes_get_the_long_window(self):
		for doctype in (
			"Sales Order",
			"Sales Invoice",
			"Job Card",
			"Payment Entry",
			"Journal Entry",
			"Customer",
			"Employee",
		):
			self.assertEqual(retention_days(doctype), BUSINESS_RETENTION_DAYS, msg=doctype)

	def test_unknown_doctype_is_treated_as_business(self):
		self.assertEqual(retention_days("Some Brand New Doctype"), BUSINESS_RETENTION_DAYS)

	def test_the_two_sets_do_not_overlap(self):
		self.assertEqual(MACHINE_DOCTYPES & BUSINESS_DOCTYPES, frozenset())

	def test_site_config_overrides_apply(self):
		conf = {
			"deleted_document_machine_retention_days": 7,
			"deleted_document_business_retention_days": 365,
		}
		self.assertEqual(retention_for_site("Scheduled Job Type", conf), 7)
		self.assertEqual(retention_for_site("Sales Order", conf), 365)

	def test_site_config_override_of_zero_falls_back_to_the_default(self):
		# a 0 would mean "delete everything now", which is never intended
		conf = {
			"deleted_document_machine_retention_days": 0,
			"deleted_document_business_retention_days": 0,
		}
		self.assertEqual(retention_for_site("Scheduled Job Type", conf), MACHINE_RETENTION_DAYS)
		self.assertEqual(retention_for_site("Sales Order", conf), BUSINESS_RETENTION_DAYS)


class TestExpiredSelection(UnitTestCase):
	def test_machine_row_expires_after_the_short_window(self):
		rows = [_row("m1", "Scheduled Job Type", 31), _row("m2", "Scheduled Job Type", 29)]
		self.assertEqual(expired_doctypes(rows, NOW), ["m1"])

	def test_business_row_survives_far_past_the_machine_window(self):
		rows = [
			_row("b1", "Sales Order", 365),
			_row("b2", "Job Card", 1000),
			_row("b3", "Payment Entry", 1824),
		]
		self.assertEqual(expired_doctypes(rows, NOW), [])

	def test_business_row_expires_after_five_years(self):
		rows = [_row("b1", "Sales Order", BUSINESS_RETENTION_DAYS + 1)]
		self.assertEqual(expired_doctypes(rows, NOW), ["b1"])

	def test_unknown_doctype_row_survives(self):
		rows = [_row("u1", "Some Brand New Doctype", 900)]
		self.assertEqual(expired_doctypes(rows, NOW), [])

	def test_rows_without_a_creation_are_kept(self):
		rows = [{"name": "x1", "deleted_doctype": "Sales Order", "creation": None}]
		self.assertEqual(expired_doctypes(rows, NOW), [])

	def test_boundary_is_inclusive_of_the_window(self):
		rows = [_row("m1", "Scheduled Job Type", MACHINE_RETENTION_DAYS)]
		self.assertEqual(expired_doctypes(rows, NOW), [])
