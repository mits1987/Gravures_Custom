# Copyright (c) 2024, Kreativ Gravures and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class WorkflowDateFieldItem(Document):
	"""One Sales Order date field that a workflow action stamps."""
