"""Aadhaar KYC Settings (Single).

The Employee fields the Aadhaar feature writes to are only created on a site
where this Single is enabled, so a site that never uses the feature does not
grow the columns (and does not show the columns in the Employee list).
"""

import frappe
from frappe.model.document import Document


class AadhaarKYCSettings(Document):
	def validate(self):
		if self.enabled and not frappe.db.exists("DocType", "Employee"):
			frappe.throw("This site has no Employee doctype, so the Aadhaar QR feature has nothing to work on.")

	def on_update(self):
		# ticking "enabled" has to make the button work straight away, without
		# waiting for the next migrate
		if self.enabled:
			from gravures_custom.patches.ensure_aadhaar_kyc_fields import ensure

			ensure()
