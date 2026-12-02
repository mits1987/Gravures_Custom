# Copyright (c) 2024, Kreativ Gravures and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class WorkflowDateFieldMapping(Document):
	"""Maps a workflow action to the Sales Order date fields to stamp.

	The mapping is keyed by the readable workflow action name (stored in the
	``action`` Link field, pointing at ``Workflow Action Master``) so that both
	the Desk client script and the Scan App resolve the same fields.

	Reading is done through
	``gravures_custom.api.workflow_mapping.get_action_date_fields``.
	"""

	def validate(self):
		self._validate_date_fields()

	def _validate_date_fields(self):
		"""Ensure every date field belongs to Sales Order and is a Date/Datetime."""
		if not self.date_fields:
			return

		invalid = []
		for row in self.date_fields:
			fieldname = row.date_field
			if not fieldname:
				continue

			# Link values are stored as "<doctype>-<fieldname>"
			if "-" in fieldname:
				dt, _sep, field = fieldname.partition("-")
			else:
				dt, field = "Sales Order", fieldname

			if dt != "Sales Order":
				invalid.append((fieldname, "not a Sales Order field"))
				continue

			cf = frappe.db.get_value(
				"Custom Field", {"dt": "Sales Order", "fieldname": field}, "fieldtype"
			)
			if not cf:
				invalid.append((fieldname, "does not exist on Sales Order"))
			elif cf not in ("Date", "Datetime"):
				invalid.append((fieldname, f"is {cf}, not Date/Datetime"))

		if invalid:
			frappe.throw(
				"Invalid date field(s): "
				+ ", ".join(f"{name} ({reason})" for name, reason in invalid),
				title="Workflow Date Field Mapping",
			)
