"""Naming series helpers for the KG bridge.

Frappe resolves a naming series part by part.  A part that an app registered
as a *naming series variable* is handed to the function that the app
registered for it, which makes it possible to put a computed value into a
document number.

``FYC`` is such a part.  It returns the financial year of the document as
two two digit years without a dash - ``2627`` for the financial year
2026-2027.  It exists because ERPNext's own ``FY`` / ``TFY`` variables
return ``2026-2027`` / ``26-27``: the dash changes the site's invoice
numbering ("KG/26-27/1" instead of "KG/2627/975") and the different prefix
would reset the number counter.

With ``FYC`` the numbering of the site stays exactly as it is
(``.ABBR./.FYC./.#`` -> ``KG/2627/976``) and rolls over on its own when the
financial year changes.
"""

import frappe


def parse_fiscal_year_variable(doc, variable=None):
	"""Return the financial year of the document as ``<start><end>``.

	The financial year runs from 1 April to 31 March, so a document dated
	between April and December belongs to the financial year that starts in
	that year, while a document dated between January and March still belongs
	to the financial year that started the year before.

	The site's own ``Fiscal Year`` records are used when they cover the
	date; otherwise the Indian financial year is assumed.
	"""
	date = None
	company = None
	if doc:
		date = doc.get("posting_date") or doc.get("transaction_date")
		company = doc.get("company")
	date = frappe.utils.getdate(date or frappe.utils.nowdate())
	if not company:
		company = frappe.db.get_default("company")

	label = ""
	try:
		from erpnext.accounts.utils import get_fiscal_year

		result = get_fiscal_year(
			date=date,
			company=company,
			truncate=True,
			raise_on_missing=False,
			verbose=0,
		)
		if result:
			label = result[0]
	except Exception:
		label = ""

	if not label:
		# no Fiscal Year record covers the date yet - use the standard year
		year = date.year if date.month >= 4 else date.year - 1
		label = f"{year % 100:02d}-{(year + 1) % 100:02d}"

	return label.replace("-", "")
