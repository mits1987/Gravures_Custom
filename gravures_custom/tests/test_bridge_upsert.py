"""Tests for the idempotent KG bridge upserts.

Run on a bench:

    bench --site krunal_test run-tests --module gravures_custom.tests.test_bridge_upsert

The rules under test are the ones the business depends on:

* a push that carries the data the target already has is a no-op - it must
  not write the document, so it must not bump ``modified`` and it must not
  create a version row,
* a push that races with another one is retried instead of failing with
  "duplicate entry" or with "has been modified after you have opened it",
* a push that really changes something writes exactly that.
"""

import datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ..bridge import receive
from ..bridge.receive import _changed_fields, _normalise, _upsert_address, _upsert_customer

CUSTOMER_NAME = "TEST BRIDGE CUSTOMER IDEMPOTENT"
ADDRESS_NAME = "TEST BRIDGE ADDRESS IDEMPOTENT"


def _customer_body(name=CUSTOMER_NAME):
	return {
		"doctype": "Customer",
		"name": name,
		"customer_name": name,
		"customer_type": "Company",
		"territory": "India",
		"gst_category": "Unregistered",
	}


def _address_body(name=ADDRESS_NAME):
	return {
		"doctype": "Address",
		"name": name,
		"address_title": name,
		"address_type": "Billing",
		"address_line1": "1 Test Street",
		"city": "Ahmedabad",
		"state": "Gujarat",
		"country": "India",
	}


class TestNormalisation(UnitTestCase):
	"""The comparison must not report a difference where there is none."""

	def test_empty_and_missing_are_the_same(self):
		self.assertIsNone(_normalise(""))
		self.assertIsNone(_normalise("   "))
		self.assertIsNone(_normalise(None))

	def test_numbers_are_compared_numerically(self):
		self.assertEqual(_normalise(0), _normalise(0.0))
		self.assertEqual(_normalise(True), _normalise(1))

	def test_dates_are_compared_as_text(self):
		self.assertEqual(_normalise(datetime.date(2026, 12, 15)), "2026-12-15")
		self.assertEqual(
			_normalise(datetime.datetime(2026, 12, 15, 10, 30)), "2026-12-15 10:30:00.000000"
		)

	def test_only_real_differences_are_reported(self):
		doc = frappe._dict({"a": "x", "b": None, "c": 1})
		self.assertEqual(_changed_fields(doc, {"a": "x", "b": "", "c": 1.0}), [])
		self.assertEqual(_changed_fields(doc, {"a": "y"}), ["a"])


class _CleanupMixin:
	def _cleanup(self):
		for doctype, name in (("Customer", CUSTOMER_NAME), ("Address", ADDRESS_NAME)):
			if not frappe.db.exists(doctype, name):
				continue
			try:
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
			except Exception:
				frappe.db.delete(doctype, name)

	def _version_count(self, doctype, name):
		return frappe.db.count("Version", {"ref_doctype": doctype, "docname": name})


class TestCustomerUpsert(_CleanupMixin, UnitTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)

	def test_a_repeated_push_does_not_write_the_customer(self):
		doc, status, _changed = _upsert_customer(_customer_body())
		self.assertEqual(status, "created")
		modified = frappe.db.get_value("Customer", doc.name, "modified")
		versions = self._version_count("Customer", doc.name)

		doc, status, changed = _upsert_customer(_customer_body())

		self.assertEqual(status, "skipped")
		self.assertEqual(changed, [])
		self.assertEqual(frappe.db.get_value("Customer", doc.name, "modified"), modified)
		self.assertEqual(self._version_count("Customer", doc.name), versions)

	def test_a_push_that_changes_something_writes_only_that(self):
		doc, status, _changed = _upsert_customer(_customer_body())
		self.assertEqual(status, "created")

		body = _customer_body()
		body["customer_type"] = "Individual"
		doc, status, changed = _upsert_customer(body)

		self.assertEqual(status, "updated")
		self.assertEqual(changed, ["customer_type"])
		self.assertEqual(
			frappe.db.get_value("Customer", doc.name, "customer_type"), "Individual"
		)

	def test_a_push_that_loses_the_insert_race_is_retried(self):
		doc, status, _changed = _upsert_customer(_customer_body())
		self.assertEqual(status, "created")
		modified = frappe.db.get_value("Customer", doc.name, "modified")

		real_find = receive._find_customer
		calls = {"count": 0}

		def blind_find(body):
			calls["count"] += 1
			# the first attempt did not see the customer: the other push had
			# not committed yet, so the insert meets a duplicate key
			return None if calls["count"] == 1 else real_find(body)

		with patch.object(receive, "_find_customer", blind_find):
			doc, status, changed = _upsert_customer(_customer_body())

		self.assertEqual(status, "skipped")
		self.assertEqual(changed, [])
		self.assertEqual(frappe.db.get_value("Customer", doc.name, "modified"), modified)


class TestAddressUpsert(_CleanupMixin, UnitTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)

	def test_a_repeated_push_does_not_write_the_address(self):
		doc, status, _changed = _upsert_address(_address_body())
		self.assertEqual(status, "created")
		modified = frappe.db.get_value("Address", doc.name, "modified")
		versions = self._version_count("Address", doc.name)

		doc, status, changed = _upsert_address(_address_body())

		self.assertEqual(status, "skipped")
		self.assertEqual(changed, [])
		self.assertEqual(frappe.db.get_value("Address", doc.name, "modified"), modified)
		self.assertEqual(self._version_count("Address", doc.name), versions)

	def test_a_push_that_changes_something_writes_only_that(self):
		doc, status, _changed = _upsert_address(_address_body())
		self.assertEqual(status, "created")

		body = _address_body()
		body["address_line1"] = "2 Test Street"
		doc, status, changed = _upsert_address(body)

		self.assertEqual(status, "updated")
		self.assertEqual(changed, ["address_line1"])
		self.assertEqual(
			frappe.db.get_value("Address", doc.name, "address_line1"), "2 Test Street"
		)
